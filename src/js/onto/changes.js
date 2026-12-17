/**
 * Module: changes — direct source changes with a host-supplied hexa transport (spec-10), as
 * `integrations/hexa/changes.py`, from an operation bundle or a view bundle with writes.
 */

import { decode, errors, Failure } from "hexa/shapes.js";
import { run } from "hexa/runtime.js";
import { loadBindingProgram } from "./binding.js";
import { Model } from "./model.js";
import { checkedDocument, requestFor, responseValue, writeRequest } from "./requests.js";
import { cleanValue, named } from "./stages.js";
import { typed } from "./types.js";
import { canonicalNumber, handleOf, isAbsent, jsonEqual } from "./values.js";
import { handleKey } from "./vocabulary.js";
import { checkedProjection, documentPayload, loadWriter, predicate, restoreWire, writeBody } from "./writing.js";

// -----------------------------------------------------------------------------
//
// DEFINITIONS
//
// -----------------------------------------------------------------------------

export const OPERATION_BUNDLE_FORMAT = "onto.operation-bundle/1";
// NOTE: A view bundle with writes: `SESSION_BUNDLE_FORMAT` of `views.js`, which imports this module.
const VIEW_BUNDLE_FORMAT = "onto.view-bundle/3";
// The provenance token of the documents a change reads.
const CHANGE_SOURCE = "api:change";
// The answer status standing for each request failure hexa reports.
const STATUSES = { BadRequest: 400, Unauthorized: 401, Forbidden: 403, NotFound: 404, Conflict: 409, Gone: 410,
	TooManyRequests: 429, Unavailable: 503, Rejected: 400 };

// -----------------------------------------------------------------------------
//
// UTILITIES
//
// -----------------------------------------------------------------------------

const send = named("SourceSend", function* (env, request) { return yield env.RequestSend(request); });
const fetchDocument = named("SourceFetch", function* (env, name, key) { return yield env.DocumentFetch(name, key); });

/** One attempt. Only the operation protocol may retry a mutation. */
async function exchange(effects, request) {
	try { return await run(effects, send, request); }
	catch (error) {
		if (!(error instanceof Failure) || error.kind !== Failure.Effect) throw error;
		const message = error.code.description.replace(/^member:Request\./, "");
		return { status: STATUSES[message] ?? 0, message };
	}
}

/** Fewest operations covering all assignments, then lexicographically first in catalogue order. */
function choose(operations, change, changes) {
	const slots = Object.keys(changes);
	if (change.effect === "create" && !change.operation) throw new Error("operation.name: name the creation operation");
	if ((change.effect === "delete" && slots.length) || (change.effect === "update" && !slots.length))
		throw new Error("operation.effect: incompatible assignments");
	const candidates = operations.filter(op => op.subject === change.type && op.effect === change.effect
		&& (change.operation == null || change.operation === op.name) && (!slots.length || op.slots.some(k => Object.hasOwn(changes, k))));
	if (slots.some(slot => !candidates.some(op => op.slots.includes(slot)))) throw new Error("readonly: unsupported slots");
	const ready = candidates.filter(op => op.unread.every(k => Object.hasOwn(changes, k)));
	if (slots.some(slot => !ready.some(op => op.slots.includes(slot)))) throw new Error("operation.unread: missing values");
	function cover(start, count, wanted) {
		if (!count) return wanted.length ? null : [];
		for (let i = start; i <= ready.length - count; i++) {
			const rest = cover(i + 1, count - 1, wanted.filter(k => !ready[i].slots.includes(k)));
			if (rest) return [ready[i], ...rest];
		}
		return null;
	}
	for (let count = 1; count <= Math.min(ready.length, Math.max(1, slots.length)); count++) {
		const choice = cover(0, count, slots);
		if (choice) return choice;
	}
	throw new Error("readonly: no matching operation");
}

/** Check a whole `change` before any effect: its assignments, chosen operations, arguments and subject key. */
function prepare(operations, change) {
	const changes = Object.create(null), seen = Object.create(null);
	for (const item of change.changes ?? []) {
		if (typeof item.p !== "string" || !Object.hasOwn(item, "v")) throw new Error("operation.change: expected assignments");
		if (Object.hasOwn(changes, item.p)) throw new Error("operation.duplicate: duplicate assignment");
		changes[item.p] = item.v;
		if (Object.hasOwn(item, "was")) seen[item.p] = item.was;
	}
	const selected = choose(operations, change, changes), op = selected[0];
	const args = change.arguments ?? {};
	if (Array.isArray(args) || typeof args !== "object" || Object.keys(args).some(k => !selected.some(o => Object.hasOwn(o.arguments, k))))
		throw new Error("operation.arguments: undeclared arguments");
	for (const [key, value] of [...Object.entries(changes), ...Object.entries(seen)])
		typed(value, selected.find(o => o.slots.includes(key)).types[key]);
	let key;
	if (change.effect === "create") {
		if (Object.hasOwn(change, "subject") || Object.keys(seen).length) throw new Error("operation.create: expected initial values only");
		key = crypto.randomUUID();
	} else {
		const subject = change.subject;
		if (!subject || Object.keys(subject).length !== 1) throw new Error("operation.subject: expected one handle or key");
		if (Object.hasOwn(subject, "handle")) {
			key = handleKey(subject.handle, op.subject);
			if (!key || handleOf(op.subject, key) !== subject.handle) throw new Error("operation.subject: invalid handle");
		} else {
			if (selected.some(o => o.nested)) throw new Error("operation.subject: nested rows require a source handle");
			key = subject.key;
		}
		if (!(typeof key === "string" && key.length) && !Number.isSafeInteger(key)) throw new Error("operation.subject: invalid key");
		if (op.types[op.recordKey].builtin === "Integer") {
			key = Number(key);
			if (!Number.isSafeInteger(key) || (subject.handle && handleOf(op.subject, key) !== subject.handle)) throw new Error("operation.subject: invalid integer");
		}
	}
	const spellings = Object.create(null);
	for (const operation of selected) for (const slot of operation.wire?.numbers ?? []) {
		if (typeof changes[slot] !== "string") continue;
		spellings[slot] = changes[slot];
		changes[slot] = canonicalNumber(changes[slot]);
	}
	return { selected, changes, seen, key, handle: handleOf(op.subject, key), args, spellings };
}

/** Bind `document` to records by source handle, each value beside its original wire value; `null` when incomplete or ambiguous. */
async function bind(effects, programs, document) {
	const records = new Map();
	for (const program of programs) {
		const items = await run(effects, program.stages.DocumentsRead, [{ src: CHANGE_SOURCE, document }]);
		if (items.length !== 1 || items[0].gaps.length) return null;
		const seen = new Set();
		for (const row of items[0].records) {
			if (row.deleted) continue;
			if (seen.has(row.handle)) return null;
			seen.add(row.handle);
			const record = records.get(row.handle) ?? { type: row.type, values: {}, raw: {} };
			if (record.type !== row.type) return null;
			const base = row.source.split("/").slice(1).map(s => s.replaceAll("~1", "/").replaceAll("~0", "~"))
				.reduce((node, k) => node?.[k], document);
			for (const [k, v] of Object.entries(row.values)) {
				if (isAbsent(v)) continue;
				const clean = cleanValue(v, {});
				if (Object.hasOwn(record.values, k) && !jsonEqual(clean, record.values[k])) return null;
				record.values[k] = clean;
				const path = program.originals?.[row.type]?.[k];
				const raw = path?.reduce((node, name) => node?.[name], base);
				if (raw !== undefined) record.raw[k] = raw;
			}
			records.set(row.handle, record);
		}
	}
	return records;
}

/** Require the typed source records and their wire spellings to agree on every snapshot.
 * Keep the original document for replacement writes, including unmodelled siblings. */
export function sourceReader(binding, records) {
	if (!binding && !records) return;
	const scopes = binding.scopes.filter(scope => Object.hasOwn(records, scope.type));
	if (!scopes.length || scopes.length !== Object.keys(records).length) throw Error("Missing source scopes");
	const program = loadBindingProgram({ ...binding, scopes });
	const checks = Object.entries(records).map(([type, spec]) => {
		const paths = binding.originals[type], numbers = new Set(spec.numbers);
		return { type, ...spec, id: paths.Id.join("."), fields: Object.entries(paths).map(([member, steps]) =>
			[member, steps.join("."), numbers.has(member)]), refs: Object.entries(spec.references ?? {}) };
	});
	return async document => {
		const rows = await bind({}, [program], document);
		if (!rows) throw Error("Incomplete source binding");
		for (const { type, path, many, id, fields, refs, owner } of checks) {
			const source = responseValue(document, path);
			const parent = owner && handleOf(owner[2], responseValue(document, owner[1]));
			for (const item of many ? source : [source]) {
				const handle = handleOf(type, responseValue(item, id)), row = rows.get(handle);
				if (row?.type !== type || !rows.delete(handle)) throw Error("Missing or ambiguous source identity");
				if (owner && row.values[owner[0]]?.ref !== parent) throw Error("Mismatched source owner");
				for (const [member, wire, numeric] of fields) {
					const raw = responseValue(item, wire);
					const expected = raw == null ? undefined : numeric ? canonicalNumber(String(raw)) : raw;
					if (!jsonEqual(row.values[member], expected)) throw Error(`Unbound source field: ${type}.${member}`);
				}
				for (const [member, [wire, target]] of refs) {
					const key = responseValue(item, wire);
					if (row.values[member]?.ref !== (key == null ? undefined : handleOf(target, key)))
						throw Error(`Unbound source reference: ${type}.${member}`);
				}
			}
		}
		if (rows.size) throw Error("Unexpected source records");
	};
}

// -----------------------------------------------------------------------------
//
// OPERATIONS
//
// -----------------------------------------------------------------------------

/** Snapshot and reconcile keyed reads. Reject partial or ambiguous answers before filtering. */
export function relatedRows(plan) {
	function bind(spec) {
		const shape = decode(spec.shape), { key, scope, identity } = spec;
		return async (read, values) => {
			const answer = await read(writeRequest(spec.request, values));
			if (errors(answer, shape).length || Object.entries(identity).some(([path, name]) =>
				responseValue(answer, path) !== values[name])) throw Error("Invalid related response");
			const list = spec.rows ? answer[spec.rows] : answer;
			const rows = spec.item ? list.map(row => row[spec.item]) : [...list];
			if ((spec.count && answer[spec.count] !== rows.length) ||
				new Set(rows.map(row => row[key])).size !== rows.length ||
				rows.some(row => scope.some(name => row[name] !== values[name]))) throw Error("Incomplete related records");
			return rows.sort((a, b) => a[key] - b[key]);
		};
	}
	const root = bind(plan), { child, addition, key } = plan;
	const nested = child && bind(child.read), when = child && decode(child.when), except = child && decode(child.except);
	const addedShape = addition && decode(addition.shape);
	return async (read, values, { normalize, changed, expect } = {}) => {
		const snapshot = async () => {
			const rows = await root(read, values);
			if (!child) return rows;
			const children = await Promise.all(rows.filter(row => !errors(row, when).length).map(async row => {
				const items = await nested(read, { ...values, [child.parameter]: row[key] });
				return items.filter(item => !changed || errors(item, except).length ||
					!changed.includes(normalize(responseValue(item, child.value))));
			}));
			return { rows, children };
		};
		const before = await snapshot();
		const ids = addition && new Set(before.map(row => row[key]));
		return async () => {
			const after = await snapshot();
			if (!addition) return jsonEqual(before, after) ? {} : null;
			const added = after.filter(row => !ids.has(row[key]));
			if (!jsonEqual(before, after.filter(row => ids.has(row[key]))) || added.length !== Number(expect)) return null;
			if (expect && (errors(added[0], addedShape).length || Object.entries(addition.match).some(
				([field, path]) => added[0][field] !== responseValue(values, path)))) return null;
			return { [addition.result]: added[0]?.[key] ?? null };
		};
	};
}

/** Predict a complete ordered collection after a command on a checked source snapshot. */
export function collectionOperations({ collection, record, key, owner, index, children, operations }) {
	const bound = Object.fromEntries(Object.entries(operations).map(([name, op]) => [name, {
		...op, project: checkedProjection(op.arguments), check: predicate(op.wire), confirm: predicate(op.saved),
		position: op.position && documentPayload(op.position), destination: op.destination && documentPayload(op.destination),
		response: op.response && decode(op.response),
	}]));
	const empty = row => children.every(child => !row[child].length);
	return {
		empty,
		plan(name, data, source) {
			const op = bound[name], values = op.project(source), expected = structuredClone(data), rows = expected[collection];
			const request = writeRequest(op.request, values);
			if (!op.check({ values, request })) throw Error("Invalid collection request");
			const confirm = saved => op.confirm({ expected, saved });
			if (op.effect === "create") {
				return { request, expected, confirm, created: true, bindCreated(result) {
					if (errors(result, op.response).length || !empty(result)) return false;
					const added = result[record];
					if (added[owner] !== values[owner] || added[index] !== rows.length ||
						rows.some(row => row[record][key] === added[key])) return false;
					rows.push(result);
					return true;
				} };
			}
			const target = rows.find(row => row[record][key] === values[op.target]);
			if (!target) return { blocked: op.blocked };
			if (op.effect === "delete") {
				if (rows.length <= op.minimum || !empty(target)) return { blocked: op.blocked };
				rows.splice(rows.indexOf(target), 1);
				rows.forEach((entry, value) => { entry[record] = op.position({ row: entry[record], value }); });
			} else if (op.effect === "move") {
				const { child, childKey, member } = op;
				const source = rows.find(row => row[child].some(link => link[childKey] === values[member]));
				if (!source) return { blocked: op.blocked };
				const [link] = source[child].splice(source[child].findIndex(item => item[childKey] === values[member]), 1);
				target[child].push(op.destination({ row: link, value: target[record][key] }));
				target[child].sort((a, b) => a[childKey] - b[childKey]);
			} else throw Error("Unknown collection effect");
			return { request, expected, confirm };
		},
	};
}

/** Plan and run direct source changes from a bundle's operations; `operations` are the host's hexa effects. */
export class SourceOperator {
	constructor(bundle, { access, implementations = {}, operations = {} } = {}, programs = null) {
		if (![OPERATION_BUNDLE_FORMAT, VIEW_BUNDLE_FORMAT].includes(bundle.format)) throw new Error(`expected ${OPERATION_BUNDLE_FORMAT}`);
		const model = new Model(bundle.source);
		this.programs = programs ?? Object.fromEntries(Object.entries(bundle.bindings).map(([id, data]) => [id, loadBindingProgram(data, model, { implementations })]));
		this.reads = bundle.reads;
		this.access = access;
		this.effects = { ...operations, policy: { ...operations.policy, retry: { default: false } } };
		if (access?.fetch) this.effects.DocumentFetch = async (name, key) => (await access.fetch(name, key)).document;
		this.operations = (bundle.operations ?? []).map(op => ({ ...op, body: op.body.map(data => loadWriter(data, implementations)) }));
	}

	/** The records of `op`'s preparatory read for `key`: empty for an absent record, `null` when the read cannot tell. */
	async read(op, key, supplied) {
		const read = this.reads[op.read];
		let document;
		if (read.request) {
			const request = requestFor(read, key), answer = supplied ?? await exchange(this.effects, request);
			if (answer.status === 404) return new Map();
			if (!(answer.status >= 200 && answer.status < 300)) return null;
			document = checkedDocument(read, op.read, key, request, answer, this.access).document;
		} else document = await run(this.effects, fetchDocument, op.read, key);
		const records = await bind(this.effects, read.bindings.map(id => this.programs[id]), document);
		const row = op.wire && records?.get(handleOf(op.subject, key));
		if (row) row.original = document;
		return records;
	}

	/** Dry-run a single update against the host's fresh HTTP answer without installing a transport. */
	async planUpdate(change, answer) {
		if (change.effect !== "update" || !Number.isInteger(answer?.status))
			throw new Error("operation.update: expected an update and a preparatory response");
		const input = prepare(this.operations, change), [op] = input.selected;
		if (input.selected.length !== 1 || !this.reads[op.read]?.request)
			throw new Error("operation.update: expected one operation with an HTTP read");
		const result = await this.execute(op, input, input.changes, true, answer);
		return { operation: op.name, slots: Object.keys(input.changes), ...result };
	}

	/** Plan (`dryRun`) or run `change`, answering `{operations}` in execution order, each with its status. */
	async changeSource(change, { dryRun = false } = {}) {
		const input = prepare(this.operations, change), remaining = { ...input.changes }, operations = [];
		for (const op of input.selected) {
			const changes = Object.fromEntries(Object.entries(remaining).filter(([k]) => op.slots.includes(k)));
			for (const k of Object.keys(changes)) delete remaining[k];
			const result = await this.execute(op, input, changes, dryRun);
			operations.push({ operation: op.name, slots: Object.keys(changes), ...result });
		}
		return { operations };
	}

	/** Run one operation for its `changes` (spec-10 "Running an update"): read, check, write, send and confirm. */
	async execute(op, { handle, key, seen, args, spellings }, changes, dryRun, answerFromHost) {
		const create = op.effect === "create", remove = op.effect === "delete";
		for (let attempt = 0; attempt < 2; attempt++) {
			const records = create ? new Map([[handle, { type: op.subject, values: {}, raw: {} }]]) : await this.read(op, key, dryRun ? answerFromHost : undefined);
			if (!records) return { status: "uncertain" };
			const row = records.get(handle);
			if (!row || row.type !== op.subject || (Object.hasOwn(row.values, op.recordKey) && String(row.values[op.recordKey]) !== String(key)))
				return { status: "conflict", current: {} };
			for (const [h, other] of records) if (h !== handle && other.type === op.subject) records.delete(h);
			const current = row.values;
			for (const [slot, allowed] of Object.entries(op.selects)) if (!Object.hasOwn(current, slot) || !allowed.includes(String(current[slot])))
				return { status: "conflict", current: { [slot]: current[slot] ?? null } };
			if (!create && Object.keys(changes).some(k => Object.hasOwn(current, k) !== Object.hasOwn(seen, k) || (Object.hasOwn(seen, k) && !jsonEqual(current[k], seen[k]))))
				return { status: "conflict", current: Object.fromEntries(Object.entries(current).filter(([k]) => Object.hasOwn(changes, k))) };
			const assigned = create && op.key ? { ...changes, [op.key]: key } : changes;
			const values = { ...op.arguments, ...args, ...current, ...assigned };
			if (!create) values[op.recordKey] = key;
			if (op.body.length) values.body = await writeBody(this.effects, op.body, records, handle, assigned);
			if (op.wire) restoreWire(op.wire, row.original, values.body, assigned, spellings);
			const request = writeRequest(op.request, values);
			if (dryRun) return { status: "planned", request };
			const answer = await exchange(this.effects, request), status = answer.status;
			if (status === op.conflict) {
				if (!attempt && op.effect === "update") continue;
				return { status: "conflict" };
			}
			if (status >= 400 && status < 500) return { status: "rejected", message: answer.message ?? answer.data ?? null };
			const success = status >= 200 && status < 300;
			if (create) {
				if (!success) {
					if (op.key && !attempt) continue;
					return { status: "uncertain" };
				}
				const rows = await bind(this.effects, op.response.map(id => this.programs[id]), answer.data);
				const keys = [...(rows?.values() ?? [])].filter(r => r.type === op.subject && Object.hasOwn(r.values, op.recordKey));
				return keys.length === 1 ? { status: "applied", key: keys[0].values[op.recordKey] } : { status: "unconfirmed" };
			}
			if (remove && success) return { status: "applied" };
			const after = await this.read(op, key);
			if (!after) return { status: "uncertain" };
			const saved = after.get(handle);
			const confirmed = remove ? !after.size : saved?.type === op.subject && Object.entries(changes).every(([k, v]) =>
				Object.hasOwn(saved.values, k) && jsonEqual(saved.values[k], v));
			return { status: confirmed ? "applied" : success ? "unconfirmed" : "uncertain" };
		}
	}
}

// EOF
