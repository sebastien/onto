/** Module: commands — bind closed edits to checked source documents or single-send transitions. */
import { capture, decode, errors, reshape, slot } from "hexa/shapes.js";
import { SourceOperator } from "./changes.js";
import { responseValue, writeRequest } from "./requests.js";
import { checkedUpdate, predicate } from "./selection.js";
import { bindOperation, bindStage, transitionReads } from "./transitions.js";
import { canonicalNumber, jsonEqual } from "./values.js";
import { checkedProjection, confirmWire, documentPayload, documentProjection, documentUpdate, selectedWriter, snapshotCheck, withDefaults } from "./writing.js";

const conflict = fields => fields.filter(value => value != null).length > 1;

/** Reprepare once only on an explicit conflict. A lost reply goes straight to confirmation. */
export async function executeCommand(send, prepare, { conflict: conflictStatus, retry, booleanReply }) {
	for (let attempt = 0; ; attempt++) {
		const change = await prepare();
		if (change.result) return change;
		let status;
		try {
			const reply = await send(change.request, true);
			status = reply.status;
			if (booleanReply && status >= 200 && status < 300 && reply.data !== true)
				status = reply.data === false ? conflictStatus : undefined;
		} catch { /* The write may have committed. */ }
		if (conflictStatus != null && status === conflictStatus) {
			if (retry && !attempt) continue;
			return { result: "conflict" };
		}
		if (status >= 400 && status < 500) return { result: "rejected", status };
		try {
			if (await change.confirm()) return { result: "applied" };
		} catch { return { result: "uncertain" }; }
		return { result: status >= 200 && status < 300 ? "unconfirmed" : "uncertain" };
	}
}

// Each read can have unrelated bindings. Decode only the selected operation and its dependencies.
const planners = new WeakMap();
function recordPlanner(bundle, spec, operation) {
	if (!operation?.wire || operation.read !== spec.read || operation.effect !== "update" ||
		!operation.slots.includes(spec.sourceSlot)) throw Error("Missing source operation for the reviewed update");
	if (!jsonEqual(operation.request, spec.request)) throw Error("Source update differs from the reviewed request");
	if (!planners.has(operation)) {
		const bindings = Object.fromEntries(bundle.reads[spec.read].bindings.map(key => [key, bundle.bindings[key]]));
		planners.set(operation, new SourceOperator({ ...bundle, bindings, operations: [operation] }));
	}
	return planners.get(operation);
}

/** Bind a single-slot correction with checked originals, optional dependent reads and full wire confirmation. */
export function recordCommand(bundle, spec, command, checks = {}) {
	const { identity, inactive, parameter, location, code } = spec;
	const op = bundle.operations.find(item => item.name === spec.operation);
	const template = bundle.reads[spec.read].request;
	for (const [name, entry] of Object.entries(spec.slots)) slot(name, decode(entry.shape));
	const shape = decode(spec.shape), path = location.join(".");
	const stages = (command?.qualification ?? []).map(stage => [bindStage(stage), stage.message]);
	const prepareChange = checkedProjection(spec.plan), confirmation = checkedProjection(spec.confirm);
	const prepareEmpty = checkedProjection(spec.emptyPlan);
	const validation = checkedProjection(spec.validation), coded = spec.coded && checkedProjection(spec.coded);
	const qualify = Object.fromEntries(Object.entries(command?.prepare ?? {}).map(([key, spec]) => [key, checkedProjection(spec)]));
	if (!identity?.length || !inactive || spec.qualified && !stages.length) throw Error("Incomplete record qualification");
	const scalar = value => code && value && typeof value === "object" ? value[code] : value;
	const comparable = value => spec.type === "decimal" && typeof value === "string" ? canonicalNumber(value) : scalar(value);
	return (send, edit) => {
		const id = edit[parameter], request = writeRequest(template, { [parameter]: id });
		async function read(request) {
			const { status, data } = await send(request);
			if (status !== 200) throw Error("Unavailable command read");
			return data;
		}
		async function fresh() {
			const data = await read(request);
			if (identity.some(key => responseValue(data, key) !== id)) throw Error("Unexpected record identity");
			if (!spec.defaults || responseValue(data, path) !== undefined) return data;
			const parent = responseValue(data, location.slice(0, -1).join("."));
			return parent && typeof parent === "object" ? withDefaults(data, spec.defaults) : data;
		}
		async function prepare() {
			const data = await fresh(), current = responseValue(data, path);
			if (responseValue(data, inactive) || comparable(current) !== comparable(edit.was))
				return { result: "conflict", current };
			const project = coded && edit.value !== null ? coded : validation;
			const validate = row => capture(project({ data: row, edit, current: responseValue(row, path) }), shape);
			validate(data);
			if (comparable(current) === comparable(edit.value)) return { result: "unchanged" };
			if (stages.length) {
				const project = qualify.both ?? (edit.was == null ? qualify.empty : qualify.observed);
				const { snapshot, keys } = project({ data, edit });
				const related = transitionReads({ reads: checks }, read);
				for (const [run, message] of stages) {
					try { await run(snapshot, keys, related); }
					catch { return { result: "rejected", message }; }
				}
			}
			const planner = recordPlanner(bundle, spec, op);
			const change = current === null ? prepareEmpty({ edit }) : prepareChange({ edit, observed: comparable(current) });
			const plan = await planner.planUpdate(change, { status: 200, data });
			if (plan.status !== "planned") throw Error("Cannot plan the reviewed update");
			return { request: plan.request, async confirm() {
				const saved = await fresh();
				if (responseValue(saved, inactive) !== false || !confirmWire(op.wire, data, saved, confirmation(edit))) return false;
				validate(saved);
				return true;
			} };
		}
		return executeCommand(send, prepare, { conflict: op?.conflict, retry: true });
	};
}

const comparisons = {
	id: String,
	scalar: value => typeof value === "number" ? String(value) : value,
	decimal: value => typeof value === "string" ? canonicalNumber(value) : value,
};

/** Bind a selected source row to its checked transition. Only the compiled operation supplies the request. */
function selectedCommand(operator, catalogue, command, envelope) {
	const { protocol, checks } = catalogue, spec = command.checked;
	function resolve(key) {
		const name = command[key], op = operator.operations.find(item => item.name === name);
		if (!op?.wire || op.effect !== "update") throw Error(`Missing source operation ${name}`);
		const read = operator.reads[op.read]?.request;
		if (!jsonEqual(op.request, { ...protocol.write, path: command[key + "Path"] }) ||
			!read || !jsonEqual(read, { ...protocol.read, path: read.path })) throw Error(`Mismatched source operation ${name}`);
		return { read, op, write: selectedWriter(operator, op, command.slots, command.presence, command.plans[key]) };
	}
	const update = resolve("operation"), remove = command.remove && resolve("remove");
	if (!spec || !jsonEqual(spec.effect.request, update.op.request) || !!spec.membership !== !!remove ||
		remove && (!jsonEqual(remove.read, update.read) || remove.op.conflict !== update.op.conflict) ||
		spec.compare && !Object.hasOwn(comparisons, spec.compare) || command.envelope && !envelope)
		throw Error(`Missing checked update ${command.operation}`);
	const write = remove ? (row, keys) => (keys.value ? update : remove).write(row, keys[spec.membership.member])
		: (row, keys) => update.write(row, keys.value);
	const prepare = checkedUpdate(spec, { ...checks, ...spec.reads, view: update.read }, write, comparisons, envelope);
	return (send, edit, principal, external) => {
		if (command.allowed && ![edit.was, edit.value].every(value => command.allowed.includes(value)))
			return { result: "rejected" };
		return executeCommand(send, () => prepare({ ...edit, principal }, async request => {
			const { status, data } = await send(request);
			if (status !== 200) throw Error("Incomplete command read");
			if (external) for (const [root, field] of command.externalDefaults ?? []) {
				const row = data[root];
				if (row && !Object.hasOwn(row, field)) row[field] = null;
			}
			return data;
		}), { conflict: update.op.conflict, booleanReply: command.booleanReply });
	};
}

function projection(spec, input) {
	for (const [key, entry] of Object.entries(spec.slots)) slot(key, decode(entry.shape));
	const shape = decode(input), template = decode(spec.template);
	return row => reshape(shape, template, row);
}

/** Bind named browser drafts to local POST routes. Observed arguments never come from the edit. */
export function sessionPosts(plans, send) {
	const commands = new Map(Object.entries(plans).map(([name, variants]) => [name, variants.map(spec =>
		({ ...spec, input: decode(spec.input), multipart: spec.multipart && decode(spec.multipart) }))]));
	function invalid() {
		throw Object.assign(Error("Invalid edit or missing record details."), { status: 400 });
	}
	function observe(source, fields) {
		return Object.fromEntries(Object.entries(fields).map(([key, path]) => {
			const value = typeof path === "string" ? responseValue(source, path) : observe(source, path);
			if (value === undefined) invalid();
			return [key, value];
		}));
	}
	return async (name, draft, ...args) => {
		const matches = commands.get(name)?.filter(({ index, value }) => index === undefined || args[index] === value);
		if (matches?.length !== 1 || !draft || typeof draft !== "object" || Array.isArray(draft)) invalid();
		const [spec] = matches;
		if (spec.index !== undefined) args.splice(spec.index, 1);
		const signal = spec.signal ? args.pop() : undefined;
		const observed = spec.observed ? observe(args.pop(), spec.observed) : {};
		if (args.length !== spec.keys.length || args.some((id, i) =>
			!Number.isSafeInteger(id) || id < 0 || id === 0 && spec.keys[i] !== spec.implicit)) invalid();
		const form = draft instanceof FormData;
		if (form ? !spec.multipart : spec.formOnly) invalid();
		const fields = form ? Object.fromEntries(draft) : draft;
		if (Object.keys(observed).some(key => Object.hasOwn(fields, key))) invalid();
		let body = spec.append ? { ...fields, ...observed } : { ...observed, ...fields };
		if (form) {
			if (Object.keys(fields).length !== [...draft.keys()].length) invalid();
			if (Object.hasOwn(fields, "file")) {
				if (!(fields.file instanceof File) || !fields.file.size) invalid();
				body.file = { name: fields.file.name, size: fields.file.size };
			}
			if (errors(body, spec.multipart).length) invalid();
			body = new FormData();
			for (const [key, value] of draft) body.append(key, value);
			for (const [key, value] of Object.entries(observed)) body.append(key, value);
		} else if (errors(body, spec.input).length) invalid();
		return send([spec.path, ...args].join("/"), body, signal);
	};
}

/** Bind session controls and inverses to host capabilities. Recheck before sending a closed edit. */
export function sessionAccess(views, argumentsByName, settings, submit) {
	const controls = new Map(), edits = new Map();
	const argumentsFor = new Map(Object.entries(argumentsByName).map(([key, spec]) => [key, projection(spec, spec.check)]));
	for (const [name, view] of Object.entries(views)) {
		if (view.controls) {
			const spec = view.controls.access;
			const enabled = predicate(spec), keys = projection(spec, spec.check);
			controls.set(name, () => enabled(settings) ? keys(settings) : null);
		}
		for (const [route, edit] of Object.entries(view.systemEdits ?? {})) {
			const project = argumentsFor.get(edit.arguments);
			if (!project || edits.has(route)) throw Error(`Invalid session binding: ${route}`);
			edits.set(route, { name, enabled: predicate(edit.access), project });
		}
	}
	return {
		controlKeys: name => controls.get(name)?.() ?? null,
		canUpdate(route, key, name) {
			const edit = edits.get(route);
			return !!edit && edit.name === name && edit.enabled({ settings, key });
		},
		systemUpdate(route, key, was, value, related = {}) {
			const edit = edits.get(route);
			if (!edit?.enabled({ settings, key })) return { result: "readonly" };
			return submit(route, edit.project({ key, related, was, value }));
		},
	};
}

/** Compile closed correction routes once. The host supplies authentication and a response decoder. */
export function correctionCatalogue(bundle, exchange) {
	const catalogue = bundle.commandOperations, operator = new SourceOperator(catalogue);
	const envelopes = new Map(), commands = new Map();
	for (const [name, spec] of Object.entries(catalogue.envelopes)) {
		envelopes.set(name, projection(spec, spec.shape));
	}
	for (const [route, command] of Object.entries(bundle.commands)) {
		const shape = decode(command.input), validation = command.validation && decode(command.validation[0]);
		const run = Object.hasOwn(bundle.corrections, route) ?
			recordCommand(bundle, bundle.corrections[route], command, catalogue.checks) :
			selectedCommand(operator, catalogue, command, envelopes.get(command.envelope));
		commands.set(route, {
			...command,
			inputError(edit) {
				if (errors(edit, shape).length) return catalogue.protocol.invalid;
				if (validation && errors(edit, validation).length) return command.validation[1];
			},
			async execute(transport, edit, principal, external) {
				const send = async (request, writing = false) => exchange(await transport(request), !writing || command.booleanReply);
				return run(send, edit, principal, external);
			},
		});
	}
	return commands;
}

/** Project an opened snapshot and qualify its controls without executing any reads or writes. */
export function commandControls(plan) {
	if (plan.flags) {
		const flags = Object.entries(plan.flags).map(([key, rule]) => [key, predicate(rule)]);
		return (_, seed) => row => Object.fromEntries(flags.map(([key, test]) => [key, !!seed && test(row)]));
	}
	const { project } = documentProjection(plan.projection), update = bindStage(plan.update);
	const actions = Object.entries(plan.actions).map(([name, action]) => [name, action, action.guards.map(bindStage)]);
	return async (snapshot, seed, edits) => {
		const before = { [plan.snapshot]: snapshot };
		const values = project(responseValue(before, plan.target));
		async function qualify(stages) {
			if (!seed) return null;
			const keys = { ...seed };
			try {
				for (const stage of stages) await stage(before, keys, () => ({}));
				return keys;
			} catch { return null; }
		}
		const keys = await qualify([update]);
		const sections = plan.sections.map(section => ({ ...section, fields: section.fields.flatMap(field => {
			const editable = !!keys && (!plan.single.includes(field.key) || keys[plan.members].length === 1);
			if (field.alternative && (!editable || edits.has(field.alternative))) return [];
			const value = values[field.key] ?? null;
			return editable || value !== null && value !== "" ? [{ ...field, value, editable }] : [];
		}) })).filter(section => section.fields.length);
		const available = {};
		for (const [name, action, stages] of actions) {
			if (!await qualify(stages)) continue;
			const offered = responseValue(before, action.choices);
			available[name] = Array.isArray(offered) ? offered.flatMap(key =>
				typeof key === "string" && Object.hasOwn(action.labels, key) ? [{ key, label: action.labels[key] }] : []) : [];
		}
		return { sections, actions: available, version: keys ? snapshot[plan.version] : null };
	};
}

function documentCommand(plan, writer, confirm) {
	const { create, target, single, members, version, snapshot, exclusive, rootDefaults } = plan.document;
	const changes = create ? documentPayload(plan.edits) : new Map(Object.entries(plan.edits).map(([key, spec]) => [key, checkedProjection(spec)]));
	const confirmation = create && checkedProjection(plan.confirmation);
	const carry = !create && checkedProjection(plan.carry), preserved = !create && snapshotCheck(plan.collateral);
	const project = checkedProjection({ ...plan.projection, fields: plan.request }), saved = predicate(plan.saved);
	const binding = documentUpdate(writer);
	return (input, before, keys, read) => {
		if (!create && before[snapshot][version] !== input.version) return { result: "conflict" };
		const edits = create ? changes(input) : changes.get(input.field)(input);
		if (keys[members].length !== 1 && single.some(key => create ? edits[key] != null : key === input.field))
			return { blocked: true };
		const details = create ? {} : carry(withDefaults(responseValue(before, target), rootDefaults));
		if (!create && (binding.project(details)[input.field] ?? null) === input.value) return { result: "unchanged" };
		binding.apply(details, edits);
		if (!create && exclusive.includes(input.field) && conflict(exclusive.map(path => responseValue(details, path))))
			return { invalid: true };
		const request = project({ keys, input, details, before: plan.document.defaults ? withDefaults(before, plan.document.defaults) : before });
		if (create) return { request, async verify(identities) {
			const after = {};
			await confirm(after, confirmation({ keys, identities }), read);
			const row = responseValue(after, target);
			return saved({ details, row }) ? "applied" : "unconfirmed";
		} };
		return { request, async verify(identities, rejected) {
			const after = await read([snapshot], keys);
			const changed = after[snapshot][version] !== input.version;
			const row = responseValue(after, target);
			if (saved({ details, row }) && preserved(before, after)) return "applied";
			return rejected ? changed ? "conflict" : "rejected" : "unconfirmed";
		} };
	};
}

/** Prepare against fresh reads. A returned command can only reconcile, never reissue, a failed write. */
export function standaloneCommands(catalogue) {
	const id = decode(catalogue.id);
	return Object.fromEntries(Object.entries(catalogue.operations).map(([name, plan]) => {
		const inputShape = decode(plan.input), initial = bindStage(plan.initial), ready = plan.ready && bindStage(plan.ready);
		const transition = plan.operation && bindOperation(plan.operation);
		const document = plan.document && documentCommand(plan, catalogue.writers[plan.document.writer],
			plan.confirm && bindStage(plan.confirm));
		const identity = plan.identity ?? plan.operation?.identity;
		return [name, {
			versioned: !!plan.version, company: !!plan.company,
			valid(input) {
				if (errors(input, inputShape).length) return false;
				return !plan.document?.create || !conflict(plan.document.exclusive.map(key => input.fields[key]));
			},
			async prepare(input, keys, readJson, digest) {
				const read = transitionReads({ reads: catalogue.reads, each: plan.each }, readJson, null, plan.operation?.preserve);
				for (const key of plan.arguments ?? []) keys[key] = input[key];
				const before = {};
				await initial(before, keys, read);
				for (const [key, path] of Object.entries(plan.existing ?? {})) {
					const value = responseValue(before, path);
					if (!errors(value, id).length) return { result: "existing", [key]: value };
				}
				if (ready) await ready(before, keys, read);
				if (plan.version) {
					const project = path => Array.isArray(path) ? path.map(project) : responseValue(before, path);
					const version = await digest(project(plan.version));
					if (!input) return { version };
					if (input.version !== version) return { stale: true };
				}
				for (const [field, path] of Object.entries(plan.offer ?? {})) {
					if (!Object.hasOwn(input, field)) continue;
					const choices = responseValue(before, path);
					if (!Array.isArray(choices) || !choices.includes(input[field])) return { blocked: true };
					keys[field] = input[field];
				}
				const change = document ? document(input, before, keys, read) : transition(before, keys, null, read);
				if (!change.request) return change;
				return { request: change.request, identity: !!identity, async reconcile(status, reply) {
					const rejected = status >= 400 && status < 500;
					if (rejected && !plan.document?.version) return { result: "rejected" };
					const identities = {};
					if (identity && !errors(reply, id).length) identities[identity] = reply;
					if (plan.identity && !Object.hasOwn(identities, identity)) return { result: "uncertain" };
					let result = "unconfirmed";
					try {
						if (document) result = await change.verify(identities, rejected);
						else if (await change.confirm(reply, identities)) result = "applied";
					} catch { /* A committed command may have an unreadable or incomplete result. */ }
					if (identity && !Object.hasOwn(identities, identity)) result = "uncertain";
					return { result, ...identities };
				} };
			},
		}];
	}));
}

// EOF
