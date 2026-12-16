/** Module: commands — bind closed edits to checked source documents or single-send transitions. */
import { decode, errors } from "hexa/shapes.js";
import { responseValue, writeRequest } from "./requests.js";
import { predicate } from "./selection.js";
import { bindOperation, bindStage, transitionReads } from "./transitions.js";
import { jsonEqual } from "./values.js";
import { documentProjection, documentUpdate } from "./writing.js";

const conflict = fields => fields.filter(value => value != null).length > 1;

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
	const { create, target, roots, single, members, version, snapshot, exclusive } = plan.document;
	const defaults = Object.fromEntries(Object.keys(writer.paths).map(key => [key, null]));
	const binding = documentUpdate(writer);
	return (input, before, keys, read) => {
		const source = responseValue(before, target);
		const edits = create ? { ...defaults, ...input.fields } : { [input.field]: input.value };
		if (!create && before[snapshot][version] !== input.version) return { result: "conflict" };
		if (keys[members].length !== 1 && single.some(key => create ? edits[key] != null : key === input.field))
			return { blocked: true };
		const details = create ? {} : structuredClone(Object.fromEntries(roots.map(key => [key, source[key] ?? null])));
		if (!create && (binding.project(details)[input.field] ?? null) === input.value) return { result: "unchanged" };
		binding.apply(details, edits);
		if (!create && exclusive.includes(input.field) && conflict(exclusive.map(path => responseValue(details, path))))
			return { invalid: true };
		for (const [key, path] of Object.entries(plan.document.copy ?? {})) keys[key] = responseValue(before, path) ?? null;
		const request = writeRequest(plan.request, { ...keys, version: input.version });
		Object.assign(request.body, details);
		if (create) return { request, async verify(identities) {
			const after = {};
			await confirm(after, { ...keys, ...identities }, read);
			const row = responseValue(after, target);
			return roots.every(key => jsonEqual(row[key], details[key])) ? "applied" : "unconfirmed";
		} };
		const expected = structuredClone(before);
		Object.assign(responseValue(expected, target), details);
		delete expected[snapshot][version];
		return { request, async verify(identities, rejected) {
			const after = await read([snapshot], keys);
			const changed = after[snapshot][version] !== input.version;
			delete after[snapshot][version];
			if (jsonEqual(expected[snapshot], after[snapshot])) return "applied";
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
