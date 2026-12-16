/**
 * Module: views — plan and retrieve rooted views over a host read catalogue, as `integrations/hexa/views.py`.
 *
 * The operator runs a bundle (`onto.view-bundle/2`) produced by Python's `viewBundle`. The host supplies
 * `access`, the only part that knows the source system:
 *
 * - `rootHandle(input, value, targetType)` translates a source identity into a target handle;
 * - `rootValue(input, handle)` reverses a source identity for a list reference filter, or answers `null`;
 * - `describe(step, value)` describes a read without performing it;
 * - `fetch(step, value)` performs it and resolves to `{document, source, emptyTypes?, emptyInputs?}`;
 *   a `ViewReadError` is reported with its reason;
 * - `discover(state, provides)` validates the bound response and returns the keys for the next read.
 *
 * `fetch` is needed only for reads without a request template; `describe` and `discover` have defaults, and an
 * optional `check(step, value, response)` checks a request's response, returning the document as `fetch` does.
 * Bundles and host operations are trusted inputs; the constructor checks the bundle format, not its full schema.
 *
 * A retrieval is one hexa run. A read with a request template is a `RequestSend` effect (an HTTP request, see
 * `hexa/http.js`); any other read is a `DocumentFetch` effect answered by `fetch`. Effects are journaled and
 * replayable, and the reads whose input is known run concurrently.
 */

import { Failure, SelectionRequest, codes, profile } from "hexa/shapes.js";
import { REGISTRY, member } from "hexa/core.js";
import { parallel, pipe, plan, validate } from "hexa/combinators.js";
import { run } from "hexa/runtime.js";
import { loadBindingProgram } from "./binding.js";
import { SourceOperator } from "./changes.js";
import { arithmetic } from "./functions.js";
import { loadMappingProgram } from "./mapping.js";
import { Model, unkeyed } from "./model.js";
import { observationsFromJson, reconcileObservations, sourceState, sourceToken } from "./observations.js";
import { ViewReadError, checkedDocument, listRequestFor, requestFor, requestTemplate, responseValue } from "./requests.js";
import {
	RE_NAME, RE_PATH, activeHandles, canonicalNumber, compareDecimals, compareTimestamps, decimalParts, intersectIntervals, jsonEqual, observationStatus, pyJson, referenceHandles, timestampValue, valueKey,
} from "./values.js";

// -----------------------------------------------------------------------------
//
// DEFINITIONS
//
// -----------------------------------------------------------------------------

export const BUNDLE_FORMAT = "onto.view-bundle/2";
/** A session's bundle: the view bundle with the store bundle (spec-09 "Bundles and runtimes"). */
export const SESSION_BUNDLE_FORMAT = "onto.view-bundle/3";
const RE_REASON = /^[A-Za-z][A-Za-z0-9]*$/;
const PROFILES = new Map();
// A read the host reports unavailable with reason `R` fails with the code `ViewRead.R`, declared on first use.
codes("ViewRead", "UnreadableResponse");

// -----------------------------------------------------------------------------
//
// UTILITIES
//
// -----------------------------------------------------------------------------

const hopKey = hop => hop.population + (hop.test !== undefined ? "?" : "");
/** Whether a row's claims include a conflicting one. */
const conflicted = (claim, subjectRoleClaim = null) => Boolean(claim.conflict || subjectRoleClaim?.conflict);
/** Whether a claim holds within the instance bound to an obligation's context population, when it has one. */
const inContext = (claim, contextPopulation, bindings) => !contextPopulation || claim.ctx === bindings[contextPopulation];
const unwrap = raw => raw && raw.ledger && Object.hasOwn(raw, "value") ? raw.value : raw;

/** Decode the `/2` wire spellings into fields, hops and projections with distinct context names. */
function viewFromBundle({ paths, selections, contexts = {}, guardedLinks, ...view }) {
	const fieldFromBundle = ({ context: association, ctx: contextType, ...field }) => ({ ...field, association, contextType });
	return {
		...view,
		paths: Object.fromEntries(Object.entries(paths).map(([alias, hops]) => [alias, hops.map(({ field, ctx: contextPopulation, ...hop }) => ({
			...hop, field: fieldFromBundle(field), contextPopulation,
		}))])),
		selections: Object.fromEntries(Object.entries(selections).map(([key, [population, field]]) => [key, {
			population, field: fieldFromBundle(field), contextPopulation: contexts[key],
		}])),
		guarded: new Map(guardedLinks.map(([parent, relation, roles, alias]) => [valueKey([parent, relation, roles]), alias])),
	};
}

/** The code of a read unavailable for `reason`: `ViewRead.<reason>`, or `ViewRead.UnreadableResponse`. */
function readCode(reason) {
	const name = `ViewRead.${typeof reason === "string" && RE_REASON.test(reason) ? reason : "UnreadableResponse"}`;
	return REGISTRY.get(name) ?? member(name);
}

/**
 * How a report names a failed read: a `ViewReadError` or `ViewRead` code by its reason, another hexa code (a failed
 * request, say) by its qualified name, anything else as `UnreadableResponse`.
 */
function readReason(error) {
	if (error instanceof ViewReadError) return typeof error.reason === "string" && RE_REASON.test(error.reason) ? error.reason : "UnreadableResponse";
	if (!(error instanceof Failure) || ![Failure.Effect, Failure.Contract].includes(error.kind)) return "UnreadableResponse";
	const code = error.code.description.replace(/^member:/, "");
	return code.startsWith("ViewRead.") ? code.slice("ViewRead.".length) : code;
}

/**
 * The message of a failed read, as a report gives it to help resolve the failure: a hexa failure's host cause (spelled
 * as its journal records it), or the error itself; none when there is no message.
 */
function readDetail(error) {
	const cause = error instanceof Failure ? error.cause : error;
	return cause === undefined || cause === null ? {} : { detail: cause instanceof Error ? cause.message || cause.name : String(cause) };
}

/** `FailureClassify` for reads: a `ViewReadError` fails with its reason's code, any other error as unreadable. */
function readClassify(error) {
	return { code: readCode(error instanceof ViewReadError ? error.reason : null), transient: error?.transient === true };
}

const documentData = response => ({ document: response.document, source: response.source, emptyTypes: [...(response.emptyTypes ?? [])], emptyInputs: [...(response.emptyInputs ?? [])] });

/** The `DocumentFetch` operation over a host `fetch`; what it throws is classified by `readClassify`. */
function documentFetch(fetch) {
	return async (step, value) => documentData(await fetch(step, value));
}

/** Convert finite numeric text to a JSON number for numeric keys; otherwise retain the value. */
function keyValue(value, builtin) {
	if (typeof value !== "string" || !["Integer", "Number"].includes(builtin)) return value;
	const number = Number(value);
	return Number.isFinite(number) ? number : value;
}

/** Check the bound's observations encoding and apply its inverse factor without rounding. */
function reverseBound(value, { type, factor }) {
	if (typeof value !== "string") throw new Error("a bound is a string-encoded scalar");
	if (type === "Date" || type === "DateTime") {
		timestampValue(value);
		if (value.includes("T") !== (type === "DateTime")) throw new Error(`expected a ${type}`);
		return value;
	}
	const number = canonicalNumber(value);
	if (type === "Integer") {
		const [mantissa, exponent = "0"] = number.split("e");
		const fractionalPlaces = mantissa.split(".")[1]?.length ?? 0;
		if (Number(exponent) < fractionalPlaces) throw new Error("expected an integer");
	}
	return factor ? arithmetic("divide", [arithmetic("multiply", [number, factor[0]]), factor[1]], { exact: true }) : number;
}

/** Each planned read's wave: 0 without a provider, one more than its last provider's otherwise. */
export function readWaves(steps, providers) {
	const waves = new Map();
	for (const name of steps) waves.set(name, Math.max(-1, ...providers.get(name).map(provider => waves.get(provider))) + 1);
	return waves;
}

const ancestorOf = hop => typeof hop.test === "string" && hop.test.startsWith("@") ? hop.test.slice(1) : null;

function memberMatches(member, asked) {
	member = unkeyed(member);
	return member === asked || member.startsWith(asked + ".");
}

/** Render a planned traversal or filter for the diagnostic path. */
export function describeHop(hop) {
	if (hop.test !== undefined) return { on: hop.population, where: hop.field.path, equals: hop.test };
	return { from: hop.parent, bind: hop.population, via: hop.field.path, reverse: Boolean(hop.reverse), ...(hop.proves ? { proves: hop.proves } : {}) };
}

function describeWitness(state, witness) {
	const hop = witness.hop, data = { from: witness.subject, source: sourceToken(state, witness.claim) ?? null, ...describeAssociation(witness.claim, witness.subjectRoleClaim) };
	if (hop.test !== undefined) return { ...data, where: hop.field.path, value: witness.value };
	return { ...data, via: hop.field.path, to: witness.value, ...(hop.reverse ? { reverse: true } : {}), ...(hop.proves ? { proves: hop.proves } : {}) };
}

/** The link's shared validity; false for disjoint role claims, null for an unbounded link. */
function roleValidity(claim, subjectRoleClaim) {
	const valids = [subjectRoleClaim.valid, claim.valid].filter(value => value !== undefined);
	return valids.length ? intersectIntervals(valids) ?? false : null;
}

/** The association witnessing a link and the validity both role claims support. */
function describeAssociation(claim, subjectRoleClaim) {
	if (!subjectRoleClaim) return {};
	const valid = roleValidity(claim, subjectRoleClaim);
	return { through: claim.s, ...(valid ? { valid } : {}) };
}

/** `datetime.now(timezone.utc).isoformat(timespec="seconds")`. */
export function clockNow(date = new Date()) {
	return date.toISOString().slice(0, 19) + "+00:00";
}

/** A short stable name for request options (FNV-1a), as Python names its profiles by digest. */
function digest(text) {
	let hash = 0x811c9dc5;
	for (let index = 0; index < text.length; index++) hash = Math.imul(hash ^ text.charCodeAt(index), 0x01000193) >>> 0;
	return hash.toString(16).padStart(8, "0");
}

function selectionProfile(options) {
	const name = "OntoView" + digest(pyJson(options));
	if (!PROFILES.has(name)) PROFILES.set(name, profile(name, { requests: new Map([[SelectionRequest, options]]) }));
	return PROFILES.get(name);
}

export { ViewReadError };

// -----------------------------------------------------------------------------
//
// OPERATIONS
//
// -----------------------------------------------------------------------------

/** A per-run index of the reconciled claims usable in a rooted view. */
export class Evidence {
	constructor(model, state) {
		Object.assign(this, { model, state, index: new Map() });
	}

	/**
	 * `[subject, value, claim, subjectRoleClaim]` for the claims that address `field`. A link is stated by its relation's claims
	 * and, when the relation has a context, by each instance of that association with both of its selected roles:
	 * `claim` is the role reaching the value and `subjectRoleClaim` the role holding the field's subject.
	 */
	rows(field) {
		const key = valueKey(field);
		if (!this.index.has(key)) {
			const rows = [];
			const symmetric = Boolean(field.relation && this.model.relations[field.relation]?.symmetric);
			const [association, startRole, endRole] = field.association ?? [];
			const roles = startRole !== endRole ? new Map() : null;
			for (const claim of this.state.claims) {
				if (claim.ctx !== undefined && claim.ctx !== null && !field.contextType) continue; // Only a contextual member's values hold within a context.
				if (field.relation && claim.rel === field.relation) {
					const [subject, other] = field.roles.map(role => claim.roles[role]);
					if (this.isA(subject, field.owner) && (other === "?" || this.isA(other, field.other))) rows.push([subject, other === "?" ? { unknown: true } : { ref: other }, claim, null]);
					if (subject !== other && symmetric && this.isA(other, field.owner)) rows.push([other, { ref: subject }, claim, null]);
				} else if (!field.relation && Object.hasOwn(claim, "p") && memberMatches(claim.p, field.member) && this.isA(claim.s, field.owner)) rows.push([claim.s, claim.v, claim, null]);
				else if (roles && (claim.p === startRole || claim.p === endRole) && this.isA(claim.s, association)) {
					const held = valueKey([claim.s, claim.p]);
					if (!roles.has(held)) roles.set(held, [claim.s, claim.p, []]);
					roles.get(held)[2].push(claim);
				}
			}
			for (const [handle, role, held] of roles?.values() ?? []) {
				if (role !== startRole) continue;
				for (const subjectRoleClaim of held) {
					for (const claim of roles.get(valueKey([handle, endRole]))?.[2] ?? []) {
						if (roleValidity(claim, subjectRoleClaim) === false) continue;
						rows.push(...this.associationRows(field, subjectRoleClaim, claim));
						if (symmetric) rows.push(...this.associationRows(field, claim, subjectRoleClaim, true));
					}
				}
			}
			this.index.set(key, rows);
		}
		return this.index.get(key);
	}

	/** The links for one orientation of a role pair; skip self-links in the mirrored orientation. */
	associationRows(field, subjectRoleClaim, claim, reverse = false) {
		const rows = [], others = referenceHandles(claim.v).filter(handle => this.isA(handle, field.other));
		for (const subject of referenceHandles(subjectRoleClaim.v)) {
			if (!this.isA(subject, field.owner)) continue;
			if (observationStatus(claim.v) === "unknown") rows.push([subject, { unknown: true }, claim, subjectRoleClaim]);
			for (const other of others) {
				if (!reverse || subject !== other) rows.push([subject, { ref: other }, claim, subjectRoleClaim]);
			}
		}
		return rows;
	}

	isA(handle, kind) {
		return this.model.isA(this.state.instances[handle]?.type ?? "", kind);
	}

	/** Retain every matching filter claim, or explain why none proves the filter. */
	test(hop, bindings) {
		const subject = bindings[hop.population];
		const checks = this.rows(hop.field).filter(([handle, , claim]) => handle === subject && inContext(claim, hop.contextPopulation, bindings));
		if (checks.some(([, , claim, roleClaim]) => conflicted(claim, roleClaim))) return [[], "conflict"];
		const ancestor = ancestorOf(hop), witnesses = [];
		for (const [, value, claim, subjectRoleClaim] of checks) {
			if (ancestor ? referenceHandles(value).includes(bindings[ancestor]) : jsonEqual(value, hop.test)) witnesses.push({ claim, hop, subject, value, subjectRoleClaim });
		}
		const states = new Set(checks.map(([, value]) => observationStatus(value)));
		const status = states.has("unknown") ? "unknown" : states.size === 1 && states.has("absent") ? "absent" : states.size === 1 && states.has("supplied") ? "notMatched" : "missing";
		return [witnesses, status];
	}

	/** Reached bindings and first stops; `blocked` can rule out a hop before inspection. */
	walk(view, population, root, blocked) {
		let paths = [[{ [view.root]: root }, []]];
		const stops = [], chain = view.paths[population];
		for (const [index, hop] of chain.entries()) {
			if (hop.test !== undefined) continue; // Applied with the edge that bound its candidate.
			const guard = index + 1 < chain.length && chain[index + 1].test !== undefined ? chain[index + 1] : null;
			const reached = [];
			for (const [bindings, trail] of paths) {
				const handle = bindings[hop.parent];
				const why = blocked(hop, bindings);
				if (why) {
					stops.push({ subject: handle, stoppedAt: hop.field.path, statuses: [why], path: trail });
					continue;
				}
				let status = "missing";
				const branches = [], rejected = [];
				for (const [subject, value, claim, roleClaim] of this.rows(hop.field)) {
					if (!inContext(claim, hop.contextPopulation, bindings)) continue;
					// An explicit `through` finishes with the second role; the previous hop proved the first.
					const subjectRoleClaim = hop.proves ? trail.at(-1).claim : roleClaim;
					if (hop.proves && (subject !== handle || roleValidity(claim, subjectRoleClaim) === false)) continue;
					const found = observationStatus(value);
					if (!hop.reverse && subject === handle && found !== "supplied") {
						status = conflicted(claim, subjectRoleClaim) ? "conflict" : found;
						continue;
					}
					for (const other of referenceHandles(value)) {
						const [start, end] = hop.reverse ? [other, subject] : [subject, other];
						if (start !== handle || !this.isA(end, view.populations[hop.population].type)) continue;
						if (conflicted(claim, subjectRoleClaim)) { status = "conflict"; continue; }
						const bound = { ...bindings, [hop.population]: end }, witness = { claim, hop, subject: handle, value: end, subjectRoleClaim };
						if (guard) {
							let reason = blocked(guard, bound), proofs = [];
							if (!reason) [proofs, reason] = this.test(guard, bound);
							if (!proofs.length) {
								rejected.push({ subject: end, stoppedAt: guard.field.path, statuses: [reason], path: [...trail, witness] });
								continue;
							}
							for (const proof of proofs) branches.push([bound, [...trail, witness, proof]]);
						} else branches.push([bound, [...trail, witness]]);
					}
				}
				reached.push(...branches);
				stops.push(...rejected.filter(item => !branches.length || valueKey(item.statuses) !== valueKey(["notMatched"])));
				if (!branches.length && !rejected.length) stops.push({ subject: handle, stoppedAt: hop.field.path, statuses: [status], path: trail });
			}
			paths = reached;
			if (!paths.length) break;
		}
		return [paths, stops];
	}
}

/** Plan, read, map and project the rooted views of a bundle. */
export class ViewOperator {
	/**
	 * `implementations`: the code of declared library functions, by `Namespace/Name`. `operations`: hexa host
	 * operations for every run, `RequestSend` for reads with a request template (e.g. from `hexa/http.js`) and
	 * optionally `FailureClassify`.
	 */
	constructor(bundle, { access, implementations = {}, operations = {} }) {
		if (![BUNDLE_FORMAT, SESSION_BUNDLE_FORMAT].includes(bundle.format)) throw new Error(`expected ${BUNDLE_FORMAT}`);
		this.bundle = bundle;
		this.access = access;
		this.operations = operations;
		this.sourceModel = new Model(bundle.source);
		this.targetModel = new Model(bundle.target);
		this.views = Object.fromEntries(Object.entries(bundle.views).map(([name, view]) => [name, viewFromBundle(view)]));
		this.reads = bundle.reads;
		this.keyTypes = bundle.keyTypes;
		this.programs = {};
		for (const [key, program] of Object.entries(bundle.bindings)) this.programs[key] = loadBindingProgram(program, this.sourceModel, { implementations });
		this.writes = bundle.operations?.length ? new SourceOperator(bundle, { access, implementations, operations }, this.programs) : null;
		this.mapping = loadMappingProgram(bundle.mapping, this.sourceModel, this.targetModel, { implementations });
	}

	/** Direct source changes use the host's transport, independently of the view's read cache. */
	async changeSource(change, options) {
		if (!this.writes) throw new Error("readonly: view has no operation declarations");
		return this.writes.changeSource(change, options);
	}

	/** Resolve selectors to declared projections, preferring exact population names. */
	select(view, fields) {
		const rooted = this.views[view];
		if (fields === null || fields === undefined) return { ...rooted.defaults };
		if (!fields.length) throw new Error("select at least one field declared by this view");
		const result = {};
		for (const spelling of fields) {
			if (Object.hasOwn(rooted.selections, spelling)) { result[spelling] = spelling; continue; }
			const keys = rooted.typeSelections[spelling] ?? [];
			if (!keys.length) throw new Error(`unknown view field '${spelling}'`);
			if (keys.length > 1) throw new Error(`ambiguous view field '${spelling}'; select one of ${keys.join(", ")}`);
			result[spelling] = keys[0];
		}
		return result;
	}

	/** Check the concrete JSON argument against its declared source key before using it for a read. */
	checkValue(input, value) {
		const t = this.keyTypes[input.key];
		let ok;
		if (t.builtin === "Integer") ok = Number.isSafeInteger(value);
		else if (t.builtin === "Number") ok = typeof value === "number" && Number.isFinite(value);
		else if (t.kind === "vocab") ok = typeof value === "string" && (t.hierarchical ? RE_PATH : RE_NAME).test(value) && (t.open || t.values.includes(value));
		else ok = typeof value === "string";
		if (!ok) throw new Error(`${input.name} requires ${t.builtin || t.path || "a vocabulary value"} for ${input.key}`);
	}

	/** Plan the required reads for a view without fetching documents (`onto.view-plan/1`). */
	async plan(view, seed, fields = null) {
		const rooted = this.views[view];
		if (!rooted) throw new Error(`unknown rooted view ${view}`);
		const param = rooted.input;
		if (valueKey(Object.keys(seed)) !== valueKey([param.name])) throw new Error(`${view} requires ${param.name}: ${param.key}`);
		let value = seed[param.name], handle = null;
		const kind = rooted.populations[rooted.root].type;
		// NOTE: A list view's seed is its query; its roots are known once its list read answers (DEC0038).
		if (param.many) value = this.compileQuery(view, value);
		else {
			this.checkValue(param, value);
			handle = this.access.rootHandle(param, value, rooted.rootTarget);
		}
		const wanted = this.select(view, fields), steps = rooted.steps, matches = rooted.matches;
		const supplier = Object.fromEntries(Object.entries(matches).map(([key, entries]) => [key, entries.length ? entries[0].supplier : null]));
		const dependents = new Map(), paths = {}, outputs = {};
		for (const [spelling, key] of Object.entries(wanted)) {
			const { population: alias, field } = rooted.selections[key];
			const child = rooted.guarded.get(valueKey([alias, field.relation ?? "", field.roles ?? []]));
			const chain = rooted.paths[child ?? alias];
			paths[spelling] = { population: alias, hops: chain.map(hop => ({ ...describeHop(hop), supplier: supplier[hopKey(hop)] ?? null })), leaf: field.path, ...(child ? { objectPopulation: child } : {}) };
			outputs[spelling] = supplier[key] ?? null;
			// Onto orders the proof. Hexa schedules each obligation up to and including the first static gap.
			for (const [obligation, at] of [...chain.map(hop => [hopKey(hop), hop.field.path]), [key, field.path]]) {
				if (!dependents.has(obligation)) dependents.set(obligation, []);
				dependents.get(obligation).push([spelling, at]);
				if (!supplier[obligation]) break;
			}
		}
		const obligations = [...dependents.keys()];
		const attributes = Object.fromEntries(Object.entries(matches).map(([key, entries]) => [key, { correspondences: entries }]));
		const options = { versions: [1], entitySets: { Proof: Object.keys(attributes) }, relations: [], maxSelections: 1, maxRelations: 0 };
		const env = { policy: { profile: selectionProfile(options), allow: Object.keys(steps) }, vocabulary: { SelectionRequest: { steps, entitySets: { Proof: { type: kind, attributes } } } } };
		const compiled = await run(env, pipe(validate(SelectionRequest), plan(SelectionRequest)), { version: 1, selections: { Proof: { from: "Proof", attributes: obligations } } });
		const reads = compiled.steps.map(({ step: name }) => {
			const read = this.reads[name];
			return { step: name, input: read.input.name, requires: steps[name].requires, bindings: read.bindingNames,
				...this.describeRead(name, read.list || read.input.key === param.key && !param.many ? value : `{${read.input.name}}`) };
		});
		const gaps = [];
		for (const gap of compiled.gaps) {
			for (const [spelling, at] of dependents.get(obligations[gap.path.at(-1)])) {
				gaps.push({ field: spelling, reason: gap.code, stoppedAt: at });
				outputs[spelling] = null;
			}
		}
		return { format: "onto.view-plan/1", view, seed: { ...seed }, root: { role: rooted.root, type: kind.slice(this.targetModel.namespace.length + 1), handle },
			...(param.many ? { query: value } : {}), fields: outputs, paths, steps: reads, gaps };
	}

	/**
	 * The plan and receipts, the reconciled target state and the read outcomes, before projection.
	 *
	 * One hexa run reads, binds and maps. A read with a request template is a `RequestSend` effect; another read is
	 * a `DocumentFetch(step, value)` effect answered by `fetch` (default `access.fetch`). Reads run in waves: a
	 * wave's effects are performed concurrently (`parallel`), each distinct request once, then its reads are
	 * checked, bound and accounted for in plan order. `now` fixes the clock; `operations` add to the operator's;
	 * `record` (a journal sink), `replay`, `signal` and `policy` (retry, concurrency) go to the run. A failed read
	 * is reported by reason and message; its outcome keeps the failure, and the journal a failed effect's details.
	 * `planned` is this view's plan when the caller has it, as a session does with its system's reads (spec-09).
	 */
	async runReads(view, seed, fields = null, { now = clockNow(), fetch = (step, value) => this.access.fetch(step, value), operations = {}, record, replay, signal, policy = {}, planned, cache, pageOutput, requests } = {}) {
		const result = planned ?? await this.plan(view, seed, fields);
		const param = this.views[view].input, steps = result.steps.map(item => item.step);
		if (Object.hasOwn(result, "query")) seed = { [param.name]: result.query };
		// The view's providers of each key, not any earlier read discovering it: the view may not take it from that one.
		const providers = new Map(result.steps.map(item => [item.step, item.requires])), waves = readWaves(steps, providers);
		// A replayed journal may name host reasons this process has not declared yet.
		for (const entry of replay ?? []) if (typeof entry?.failure?.code === "string" && entry.failure.code.startsWith("ViewRead.")) readCode(entry.failure.code.slice("ViewRead.".length));
		const env = { FailureClassify: readClassify, ...this.operations, ...operations, ClockRead: () => now, DocumentFetch: documentFetch(fetch),
			policy: { maxNodes: 500000, ...policy }, ...(record ? { record } : {}), ...(replay ? { replay } : {}), ...(signal ? { signal } : {}) };
		const operator = this;
		const send = parallel(function* ReadSend(env, [operation, ...args]) {
			try { return { status: "ok", result: yield env[operation](...args) }; }
			catch (error) {
				if (error instanceof Failure && error.kind === Failure.Defect) throw error;
				return { status: "unavailable", reason: readReason(error), failure: error };
			}
		});
		function* ViewRetrieve(env) {
			const values = new Map(), outputs = new Map(), sent = new Map();
			for (let wave = 0; wave <= Math.max(-1, ...waves.values()); wave++) {
				const names = steps.filter(name => waves.get(name) === wave), items = [], effects = new Map();
				for (const name of names) {
					const inputs = operator.readValues(name, providers.get(name), param, seed, outputs);
					values.set(name, inputs.flatMap(value => (requests?.get(name) ?? [null]).map(page => [value, page])));
					for (const [value, page] of values.get(name)) {
						const id = valueKey([name, value, page]), held = cache?.recall(id);
						if (held) {
							items.push([name, value, id, { held }]);
							continue;
						}
						const item = operator.readEffect(name, value, page);
						items.push([name, value, id, item]);
						if (item.key !== undefined && !sent.has(item.key) && !effects.has(item.key)) effects.set(item.key, item.effect);
					}
				}
				const results = effects.size ? yield* send(env, [...effects.values()]) : [];
				[...effects.keys()].forEach((key, index) => sent.set(key, results[index]));
				for (const name of names) outputs.set(name, []);
				for (const [name, value, id, item] of items) {
					let output = item.held ?? (yield* operator.readProcess(env, name, value, item, sent.get(item.key)));
					cache?.keep(id, output);
					if (pageOutput) output = pageOutput(name, output, outputs.get(name).length);
					const limit = operator.views[view].max ?? 100;
					if (output.related?.length > limit) {
						output.gaps.push({ step: name, reason: "KeyLimit", limit });
						output.related.length = limit;
					}
					outputs.get(name).push(output);
				}
			}
			const logs = steps.flatMap(name => outputs.get(name).flatMap(output => output.status === "ok" ? output.logs : []));
			return { values, outputs, mapped: logs.length ? unwrap(yield* operator.mapping.stages.MappingRead(env, sourceState(operator.sourceModel, logs))) : null };
		}
		const { values, outputs, mapped } = await run(env, ViewRetrieve);
		const emptyInputs = new Set(), calls = [], outcomes = new Map();
		const outcome = (name, item) => { if (!outcomes.has(name)) outcomes.set(name, []); outcomes.get(name).push(item); };
		for (const name of steps) {
			const read = this.reads[name];
			if (!values.get(name).length) {
				outcome(name, { handles: new Set(), status: emptyInputs.has(read.input.key) ? "empty" : "unavailable", emptyTypes: [] });
				if (!emptyInputs.has(read.input.key)) result.gaps.push({ step: name, reason: "MissingInput", input: read.input.name });
			}
			values.get(name).forEach(([value, page], index) => {
				const output = outputs.get(name)[index], ok = output.status === "ok";
				if (read.list) this.listRows(view, result, output);
				const description = page ? requestFor(read, value, page) : this.describeRead(name, value);
				const receipt = { step: name, input: { [read.input.name]: value }, ...description, status: output.status };
				calls.push(receipt);
				result.gaps.push(...output.gaps);
				if (ok) {
					for (const key of output.emptyInputs) emptyInputs.add(key);
					if (read.provides) receipt.discovered = { [read.provides.name]: output.related ?? output.discovered };
				} else result.gaps.push({ step: name, input: receipt.input, reason: output.reason, ...readDetail(output.failure) });
				const keys = read.list ? output.discovered ?? [] : [value];
				const handles = new Set(keys.flatMap(key => this.bundle.inputTargets[read.input.key].map(kind => this.access.rootHandle(read.input, key, kind))));
				outcome(name, { handles, status: output.status, emptyTypes: ok ? output.emptyTypes : [], ...(ok ? {} : { failure: output.failure }) });
			});
		}
		let state = { format: "onto.observations/1", obs: { ontology: this.targetModel.namespace, scope: null }, sources: {}, instances: {}, claims: [], retractions: [] };
		if (mapped) {
			result.gaps.push(...mapped.gaps.map(gap => ({ target: gap.target, reason: gap.reason, src: gap.src ?? null, location: gap.location ?? null, handle: gap.handle ?? null, origin: gap.origin ?? null })));
			const { warnings, ...reconciled } = reconcileObservations(this.targetModel, observationsFromJson(mapped.log));
			state = reconciled;
		}
		result.calls = calls;
		if (Object.hasOwn(result, "query") && !Object.hasOwn(result, "rows")) Object.assign(result, { rows: [], total: null, page: result.query.page, next: null });
		return [result, state, outcomes];
	}

	// -- List views ---------------------------------------------------------------

	/** A list view's query as its list read's parameters, with the page it asks for, from the view's query table (spec-09 "Key queries"). */
	compileQuery(view, query) {
		const rooted = this.views[view], table = rooted.list;
		if (!table) throw new Error(`${view}: no list read of ${rooted.input.path}`);
		if (!query || typeof query !== "object" || Array.isArray(query) || Object.keys(query).some(key => !["filter", "search", "sort", "page"].includes(key)))
			throw new Error(`${view}: a query is {filter?, search?, sort?, page?}`);
		const parameters = {}, filter = query.filter, search = query.search, stored = [], modes = new Set(), requirements = [];
		let empty = false;
		if (search != null && typeof search !== "string") throw new Error(`${view}: a search is text`);
		if (search) {
			if (table.search === undefined) throw new Error(`Session.Unsearchable: ${view}'s list read takes no search`);
			parameters[table.search] = search;
		}
		const predicates = filter == null ? [] : filter && typeof filter === "object" && valueKey(Object.keys(filter)) === valueKey(["and"]) ? filter.and : [filter];
		if (!Array.isArray(predicates)) throw new Error(`${view}: and lists predicates`);
		for (const predicate of predicates) {
			if (predicate && typeof predicate === "object" && valueKey(Object.keys(predicate)) === valueKey(["not"])) {
				// NOTE: A store-held predicate under `not` excludes the keys an index finds (spec-09 "Key queries").
				stored.push(ViewOperator.storePredicate(view, table, predicate.not));
				modes.add("exclude");
				continue;
			}
			if (predicate && typeof predicate === "object" && Object.hasOwn(table.stores ?? {}, predicate.field)) {
				stored.push(ViewOperator.storePredicate(view, table, predicate));
				modes.add("include");
				continue;
			}
			const operators = predicate && typeof predicate === "object" ? Object.keys(predicate).filter(key => key !== "field") : [];
			if (operators.length !== 1 || typeof predicate.field !== "string") throw new Error(`${view}: a predicate names a field and one operator`);
			const [operator] = operators;
			let value = predicate[operator];
			const filters = Object.hasOwn(table.filters, predicate.field) ? table.filters[predicate.field] : {};
			const entry = Object.hasOwn(filters, operator) ? filters[operator] : null;
			if (!entry) throw new Error(`Session.Unfilterable: ${view} cannot filter ${predicate.field} by ${operator}`);
			requirements.push(...Object.entries(entry.requires ?? {}));
			if (entry.bound) {
				try {
					value = reverseBound(value, entry.bound);
				} catch (error) {
					throw new Error(`Session.Unfilterable: ${predicate.field}: ${error.message}`);
				}
			} else if (entry.reference) {
				value = this.referenceFilter(predicate.field, operator, value, entry.reference);
				if (value == null || Array.isArray(value) && !value.length) empty = true;
			} else if (entry.values) {
				const items = operator === "in" ? value : [value];
				if (!Array.isArray(items) || items.some(item => typeof item !== "string" || !Object.hasOwn(entry.values, item)))
					throw new Error(`Session.Unfilterable: ${predicate.field} has no source value for ${JSON.stringify(value)}`);
				// NOTE: A target value may stand for several source values, which the list read's `in` takes (DEC0039).
				const listed = operator === "in" || items.some(item => Array.isArray(entry.values[item]));
				const sources = items.flatMap(item => entry.values[item]);
				value = listed ? [...new Set(sources)] : sources[0];
			}
			const key = entry.parameter, previous = parameters[key];
			if (!Object.hasOwn(parameters, key)) parameters[key] = value;
			else if (entry.bound) {
				const order = ["Date", "DateTime"].includes(entry.bound.type)
					? compareTimestamps(timestampValue(value), timestampValue(previous))
					: compareDecimals(decimalParts(value), decimalParts(previous));
				if (["gt", "gte"].includes(operator) ? order > 0 : order < 0) parameters[key] = value;
			} else if (operator === "contains" && previous !== value) {
				throw new Error(`Session.Unfilterable: ${predicate.field} needs two substring filters`);
			} else requirements.push([key, value]);
		}
		for (const [key, required] of requirements) {
			const actual = Object.hasOwn(parameters, key) ? parameters[key] : required;
			if (Array.isArray(required)) {
				if (!Array.isArray(actual)) throw new Error(`Session.Unfilterable: ${key} expects a list`);
				parameters[key] = actual.filter(value => required.includes(value));
				if (!parameters[key].length) empty = true;
			} else if (actual !== required) empty = true;
			else parameters[key] = required;
		}
		const { sort = [] } = query, orders = [];
		if (!Array.isArray(sort) || !table.multipleSort && sort.length > 1) throw new Error(`Session.Unsortable: ${view} sorts by one field`);
		if (!sort.length && table.sortDefault !== undefined) {
			orders.push([table.sortDefault, table.sortDefaultDirection ?? "asc"]);
		}
		for (const item of sort) {
			if (!item || typeof item !== "object" || Object.hasOwn(item, "field") === Object.hasOwn(item, "source"))
				throw new Error(`Session.Unsortable: ${view} cannot sort by ${JSON.stringify(item)}`);
			const source = Object.hasOwn(item, "source"), names = source ? table.sourceSorts ?? {} : table.sorts;
			const attr = source ? item.source : item.field, { direction = "asc" } = item;
			const spelling = typeof attr === "string" && Object.hasOwn(names, attr) ? names[attr] : undefined;
			if (spelling === undefined || !["asc", "desc"].includes(direction) || (direction === "desc" && !table.direction)) throw new Error(`Session.Unsortable: ${view} cannot sort by ${JSON.stringify(item)}`);
			orders.push([spelling, direction]);
		}
		if (orders.length) {
			parameters[table.sort] = table.multipleSort ? orders.map(([name]) => name) : orders[0][0];
			if (table.direction) {
				const directions = this.reads[table.read].list.parameters[table.direction];
				const values = orders.map(([, direction]) => directions[direction]);
				parameters[table.direction] = table.multipleSort ? values : values[0];
			}
		}
		// NOTE: A page is no larger than the view's limit hint nor than the system's list answers (spec-09 "List reads").
		const page = query.page ?? {}, limit = Math.min(rooted.max ?? 100, table.page?.max ?? rooted.max ?? 100);
		const size = page.size ?? rooted.page ?? limit, number = page.number ?? 1;
		if (!Number.isInteger(size) || !Number.isInteger(number) || size < 1 || number < 1) throw new Error(`${view}: a page has a number from 1 and a positive size`);
		if (size > limit) throw new Error(`Session.PageTooLarge: ${view} reads at most ${limit} rows a page`);
		if (table.page?.number !== undefined) parameters[table.page.number] = number - 1 + table.page.first;
		if (table.page?.size !== undefined) parameters[table.page.size] = size;
		const compiled = { parameters, page: { number, size }, ...(empty ? { empty: true } : {}) };
		if (stored.length) {
			const indexes = new Set(stored.map(([index]) => index)), keys = modes.size === 1 ? table.keys?.[[...modes][0]] : undefined;
			if (indexes.size > 1 || !keys) throw new Error(`Session.Unfilterable: ${view} filters its store-held fields with one index, all included or all excluded`);
			const filters = stored.map(([, item]) => item);
			compiled.keys = { index: [...indexes][0], filter: filters.length === 1 ? filters[0] : { and: filters }, mode: [...modes][0], ...keys };
		}
		return compiled;
	}

	/** Reverse reference values to source keys. A null or empty list means the predicate can match no row. */
	referenceFilter(field, operator, value, reference) {
		if (operator === "exists" && value === true) return true;
		const items = operator === "in" ? value : [value];
		if (operator === "exists" || !Array.isArray(items) || items.some(item => !item || typeof item !== "object"
			|| Object.keys(item).length !== 1 || typeof item.ref !== "string" || !RE_NAME.test(item.ref)))
			throw new Error(`Session.Unfilterable: ${field} needs a reference, references for in, or exists: true`);
		if (items.length && typeof this.access.rootValue !== "function") throw new Error(`Session.Unfilterable: ${field} needs the host's rootValue`);
		const input = { name: "reference", ...reference, key: `${reference.path}.${reference.attr}` };
		const keys = [...new Set(items.map(({ ref }) => this.access.rootValue(input, ref)).filter(key => key != null))];
		return operator === "in" ? keys : keys[0] ?? null;
	}

	/** A predicate on a store-held field as its index's filter: `eq`, `in`, or `exists` (spec-08 "Indexes"). */
	static storePredicate(view, table, predicate) {
		const entry = predicate && typeof predicate === "object" ? table.stores?.[predicate.field] : undefined;
		const operators = predicate && typeof predicate === "object" ? Object.keys(predicate).filter(key => key !== "field") : [];
		if (!entry || operators.length !== 1 || !["eq", "in", "exists"].includes(operators[0]) || operators[0] === "exists" && predicate.exists !== true)
			throw new Error(`Session.Unfilterable: ${view} cannot filter ${JSON.stringify(predicate)} through an index`);
		const [operator] = operators;
		return [entry.index, operator === "exists" ? { exists: entry.column } : { [operator]: [entry.column, predicate[operator]] }];
	}

	/** A list page's rows in the list read's order, each with its key and root handle; the total; and the next page while more rows remain. */
	listRows(view, result, output) {
		const page = result.query.page, keys = output.status === "ok" ? output.discovered : [];
		const total = output.status === "ok" ? output.total ?? null : null;
		const more = Number.isInteger(total) ? page.number * page.size < total : keys.length === page.size;
		const rooted = this.views[view];
		Object.assign(result, { rows: keys.map(key => ({ key, handle: this.access.rootHandle(rooted.input, key, rooted.rootTarget) })),
			total, page, next: more ? { number: page.number + 1, size: page.size } : null });
	}

	/** The host's description of a read, else its request (its template while the value is the placeholder `{name}`). */
	describeRead(name, value) {
		const read = this.reads[name];
		if (read.list && value.empty) return {};
		if (typeof this.access?.describe === "function") return this.access.describe(name, value);
		if (!read.request) return {};
		if (read.list) return listRequestFor(read, value.parameters);
		return value === `{${read.input.name}}` ? requestTemplate(read) : requestFor(read, value);
	}

	/** A read's input values: the seed, or what its `providers` (earlier waves) discovered, in order, each once. */
	readValues(name, providers, param, seed, outputs) {
		if (this.reads[name].input.key === param.key && !providers.length) return [seed[param.name]];
		return [...new Set(providers.flatMap(provider => {
			const related = this.reads[provider].list && this.reads[name].input.key !== param.key;
			return (outputs.get(provider) ?? []).flatMap(output => output.status !== "ok" ? [] : related ? output.related : output.discovered);
		}))];
	}

	/** The effect a read needs, `[operation, ...arguments]`, keyed so that equal requests are sent once. */
	readEffect(name, value, page) {
		const read = this.reads[name];
		if (read.list && value.empty) return { empty: true };
		let effect;
		try {
			// NOTE: The host runs the index query and the list read, and answers only the list read (spec-09 "Key queries").
			if (read.list && value.keys) effect = ["KeyQuery", { read: name, request: listRequestFor(read, value.parameters), keys: value.keys }];
			else effect = read.request ? ["RequestSend", read.list ? listRequestFor(read, value.parameters) : requestFor(read, value, page)] : ["DocumentFetch", name, value];
		}
		catch (error) {
			if (error instanceof Failure) return { failure: error };
			throw error;
		}
		return { effect, key: valueKey(effect) };
	}

	/** The document of a read from its effect's result: a request's response, checked by the host's `check`. */
	readDocument(name, value, effect, result) {
		if (effect[0] === "DocumentFetch") return result;
		const request = effect[0] === "KeyQuery" ? effect[1].request : effect[1];
		return checkedDocument(this.reads[name], name, value, request, result, this.access);
	}

	/** Without a host `discover`: the provided key's values on the bound instances of its type, in claim order. */
	discoverKeys(state, provides) {
		if (!provides) return [];
		const builtin = this.keyTypes[provides.key]?.builtin, found = [];
		for (const claim of state.claims) {
			const instance = state.instances[claim.s], value = claim.v;
			if (claim.p === provides.attr && !claim.conflict && instance && this.sourceModel.isA(instance.type, provides.path)
				&& ["string", "number"].includes(typeof value)) found.push(keyValue(value, builtin));
		}
		return [...new Set(found)];
	}

	/** Discover related keys only for the selected rows of a locally paged response. */
	relatedKeys(state, read, rows, local) {
		if (!rows.length) return [];
		if (typeof this.access?.discover === "function")
			return [...new Set(local ? this.access.discover(state, read.provides, rows) : this.access.discover(state, read.provides))];
		if (local) {
			const builtin = this.keyTypes[read.input.key].builtin;
			const roots = new Set(state.claims.filter(c => c.p === read.input.attr && !c.conflict
				&& this.sourceModel.isA(state.instances[c.s].type, read.input.path) && rows.includes(keyValue(c.v, builtin))).map(c => c.s));
			const linked = new Set(state.claims.flatMap(c => roots.has(c.s) && !c.conflict ? referenceHandles(c.v) : []));
			state = { ...state, claims: state.claims.filter(c => linked.has(c.s)) };
		}
		return this.discoverKeys(state, read.provides);
	}

	/** One read after its effect: the document, its bindings and discovered keys. A failure makes it unavailable, with a reason. */
	*readProcess(env, name, value, item, sent) {
		const read = this.reads[name], gaps = [], logs = [];
		if (item.failure) return { status: "unavailable", gaps: [], reason: readReason(item.failure), failure: item.failure };
		if (item.empty) sent = { status: "ok", result: { empty: true } };
		if (sent.status !== "ok") return { status: "unavailable", gaps: [], reason: sent.reason, failure: sent.failure };
		// NOTE: An include no key matched: the host read nothing, and the page has no rows.
		if (read.list && sent.result?.empty) return { status: "ok", logs: [], gaps: [], discovered: [], related: [], emptyTypes: [], emptyInputs: [], total: 0 };
		try {
			const response = this.readDocument(name, value, item.effect, sent.result);
			for (const key of read.bindings) {
				const bound = unwrap(yield* this.programs[key].stages.BindingRead(env, [{ src: response.source, document: response.document }]));
				logs.push(bound.log);
				gaps.push(...bound.gaps.map(gap => ({ step: name, target: gap.target, reason: gap.reason, src: gap.src ?? null, location: gap.location ?? null, handle: gap.handle ?? null, origin: gap.origin ?? null })));
			}
			const state = sourceState(this.sourceModel, logs);
			let discovered, total, related;
			if (read.list) {
				// NOTE: A list read's rows are the keys on the instances its bindings state, in their order (spec-09).
				discovered = this.discoverKeys(state, read.input);
				if (read.list.total) total = responseValue(sent.result.data, read.list.total);
				const local = !Object.values(read.list.parameters).some(item => item.kind === "page");
				if (local) {
					// NOTE: A list read without page parameters is read whole; the session keeps the page asked for.
					discovered = discovered.slice((value.page.number - 1) * value.page.size).slice(0, value.page.size);
				}
				if (read.provides) {
					related = this.relatedKeys(state, read, discovered, local);
					for (const key of related) this.checkValue(read.provides, key);
				}
			} else discovered = typeof this.access?.discover === "function" ? [...this.access.discover(state, read.provides ?? null)] : this.discoverKeys(state, read.provides);
			for (const key of read.provides || read.list ? discovered : []) this.checkValue(read.list ? read.input : read.provides, key);
			return { status: "ok", logs, gaps, discovered, related, emptyTypes: response.emptyTypes, emptyInputs: response.emptyInputs,
				...(read.contextFields && { context: Object.fromEntries(read.contextFields.filter(key => Object.hasOwn(response.document, key))
					.map(key => [key, response.document[key]])) }),
				...(Number.isInteger(total) ? { total } : {}) };
		} catch (error) {
			if (error instanceof Failure && error.kind === Failure.Defect) throw error;
			return { status: "unavailable", gaps, reason: readReason(error), failure: error };
		}
	}

	/** Only the leaves reached from this seed, with the claims that established each path. */
	project(state, result, outcomes, selected = null) {
		const facts = [], coverage = [], view = this.views[result.view];
		// NOTE: A list view's projection walks from each row's root, and its facts name their row (spec-09 "Rows").
		const graph = new Evidence(this.targetModel, state), many = Object.hasOwn(result, "rows");
		const roots = many ? result.rows.map(row => row.handle) : [result.root.handle];
		const gaps = Object.fromEntries(result.gaps.filter(gap => Object.hasOwn(gap, "field")).map(gap => [gap.field, gap.reason]));
		for (const [spelling, key] of Object.entries(this.select(result.view, Object.keys(result.fields)))) {
			const { population: alias, field, contextPopulation } = view.selections[key];
			const supplier = result.fields[spelling], path = result.paths[spelling], child = path.objectPopulation;
			const chain = view.paths[child ?? alias];
			const hopSuppliers = new Map(chain.map((hop, index) => [hopKey(hop), path.hops[index].supplier]));
			const blocked = (step, population, bindings, other = "") => {
				if (Array.isArray(step)) {
					// NOTE: A projection with a supplier in each holder (spec-09 "Keyed elements") is blocked when all are.
					const reasons = step.map(item => blocked(item, population, bindings, other));
					return reasons.includes(null) ? null : reasons.includes("unavailable") ? "unavailable" : reasons[0];
				}
				if (!step) return gaps[spelling] === "SelectionRequest.NotSupplied" ? "notSupplied" : "unmapped";
				let cases = outcomes.get(step) ?? [];
				for (const handle of Object.values(bindings).reverse()) {
					const scoped = cases.filter(item => item.handles.has(handle));
					if (scoped.length) { cases = scoped; break; }
				}
				if (cases.length && cases.every(item => item.status === "unavailable")) return "unavailable";
				if (cases.length && cases.every(item => item.status === "empty" || item.emptyTypes.includes(view.populations[population].type) || item.emptyTypes.includes(other))) return "empty";
				return null;
			};
			for (const root of roots) {
				const row = many ? { row: root } : {};
				const [reached, stops] = graph.walk(view, child ?? alias, root, (hop, bound) => blocked(hopSuppliers.get(hopKey(hop)), hop.population, bound));
				if (selected === null) coverage.push(...stops.map(stop => ({ field: spelling, population: alias, ...row, ...stop, path: stop.path.map(witness => describeWitness(state, witness)) })));
				const incoming = view.paths[alias].find(hop => hop.population === alias && hop.test === undefined);
				const returnsToParent = field.relation && incoming && incoming.field.relation === field.relation
					&& valueKey(field.roles) === valueKey(incoming.reverse ? incoming.field.roles : [...incoming.field.roles].reverse());
				for (const [bindings, trail] of reached) {
					const handle = bindings[alias], seen = new Set();
					const reason = blocked(supplier, alias, bindings, field.other ?? "");
					for (const [subject, value, claim, roleClaim] of reason === null ? graph.rows(field) : []) {
						if (subject !== handle || !inContext(claim, contextPopulation, bindings)) continue; // Another subject's value, or one holding within another context.
						if (returnsToParent && value?.ref !== bindings[incoming.parent]) continue; // Returning a filing/review link back to the root must preserve that root.
						if (child) {
							const edge = trail.at(-2); // The last witness is the object filter, immediately after its incoming edge.
							if (value?.ref !== bindings[child] || edge.subjectRoleClaim !== roleClaim
								|| (Object.hasOwn(edge.claim, "rel") || roleClaim) && edge.claim !== claim) continue;
						}
						if (selected !== null) {
							for (const item of [claim, roleClaim]) if (item) selected.add(item);
							for (const witness of trail) for (const item of [witness.claim, witness.subjectRoleClaim]) if (item) selected.add(item);
							continue;
						}
						// An association's role claim states a link, not a member of the field.
						const member = roleClaim ? field.member : claim.p ?? field.member;
						facts.push({ field: spelling, population: alias, subject: handle, value, ...row, source: sourceToken(state, claim) ?? null,
							path: trail.map(witness => describeWitness(state, witness)), ...(member !== field.member ? { member } : {}),
							...Object.fromEntries(["cur", "unit", "period", "scale", "valid", "at", "ctx", "conflict"].filter(name => Object.hasOwn(claim, name)).map(name => [name, claim[name]])),
							...describeAssociation(claim, roleClaim), ...(conflicted(claim, roleClaim) ? { conflict: true } : {}) });
						seen.add(conflicted(claim, roleClaim) ? "conflict" : value && typeof value === "object" && value.partial ? "partial" : observationStatus(value));
					}
					if (selected === null) {
						coverage.push({ field: spelling, population: alias, subject: handle, ...row, statuses: [...(seen.size ? seen : new Set([reason ?? "missing"]))].sort(),
							...(seen.has("supplied") ? {} : { stoppedAt: field.path, path: trail.map(witness => describeWitness(state, witness)) }) });
					}
				}
			}
		}
		return [facts, coverage];
	}

	/** Explain the reads, proven answers and missing links (`onto.view-report/1`). */
	async report(view, seed, fields = null, options = {}) {
		const [result, state, outcomes] = await this.runReads(view, seed, fields, options);
		result.format = "onto.view-report/1";
		[result.facts, result.coverage] = this.project(state, result, outcomes);
		return result;
	}

	/** Native observations: the selected claims and the evidence that connects them to the seed. */
	async retrieve(view, seed, fields = null, options = {}) {
		const [result, state, outcomes] = await this.runReads(view, seed, fields, options);
		return this.retrieved(state, result, outcomes);
	}

	retrieved(state, result, outcomes) {
		const selected = new Set();
		this.project(state, result, outcomes, selected);
		const claims = state.claims.filter(claim => selected.has(claim));
		const handles = activeHandles(claims), sources = new Set(claims.map(claim => claim.src));
		const header = Object.fromEntries(Object.entries(state.obs).filter(([key]) => ["ontology", "rev", "scope"].includes(key)));
		for (const key of ["at", "by", "src", "conf"]) if (claims.length && Object.hasOwn(claims[0], key) && claims.every(claim => claim[key] === claims[0][key])) header[key] = String(claims[0][key]);
		return { format: "onto.observations/1", obs: header, sources: Object.fromEntries(Object.entries(state.sources).filter(([key]) => sources.has(key))),
			instances: Object.fromEntries(Object.entries(state.instances).filter(([handle]) => handles.has(handle)).map(([handle, item]) => [handle, { type: item.type }])),
			claims, retractions: [] };
	}
}

// EOF
