/**
 * Module: writing — spec-06 body projections and spec-10 originals matched by source handle and slot, the part of
 * `integrations/hexa/writing.py` that operations need.
 */

import { Policy, collect, each, project } from "hexa/combinators.js";
import { run } from "hexa/runtime.js";
import { Registry } from "./program.js";
import { named, namedStage, registerFunctions } from "./stages.js";
import { isAbsent, isUnknown, jsonEqual } from "./values.js";

// -----------------------------------------------------------------------------
//
// UTILITIES
//
// -----------------------------------------------------------------------------

const clock = named("WriteClock", function* (env) { return yield env.ClockRead(); });

/** Set `fields` on the node `steps` lead to from `node`, creating the containers on the way; answers that node. */
function place(node, steps, fields) {
	for (const [index, step] of steps.entries()) {
		const empty = typeof steps[index + 1] === "object" ? [] : {};
		const key = step.each ? node.length : step.index ?? step;
		if (!Object.hasOwn(node, key) || node[key] === null)
			Object.defineProperty(node, key, { value: empty, enumerable: true, configurable: true, writable: true });
		node = node[key];
	}
	for (const [key, value] of Object.entries(fields))
		Object.defineProperty(node, key, { value, enumerable: true, configurable: true, writable: true });
	return node;
}

/** Drop the objects left empty, in place. */
function prune(fields) {
	for (const [key, value] of Object.entries(fields)) {
		if (!value || typeof value !== "object" || Array.isArray(value)) continue;
		prune(value);
		if (!Object.keys(value).length) delete fields[key];
	}
}

const fieldAt = (object, path) => path.reduce((node, key) => node != null && Object.hasOwn(node, key) ? node[key] : undefined, object);

/** Restore only declared wire positions, never the rest of a read object. */
export function restoreWire(wire, original, body, changes, spellings) {
	for (const [key, source, target, nullable, reference] of wire.leaves) {
		const parent = fieldAt(original, source.slice(0, -1));
		const value = Object.hasOwn(changes, key) ? changes[key] : nullable && parent === null ? null : fieldAt(original, source);
		if (value === null) {
			// Only a clear, or a parent read as null, collapses the parent: an unrelated edit keeps a null leaf.
			const path = nullable && (Object.hasOwn(changes, key) || parent === null) ? target.slice(0, -1) : target;
			place(body, path.slice(0, -1), { [path.at(-1)]: null });
		} else if (value === undefined) {
			if (fieldAt(body, target) !== undefined) throw new Error(`operation.wire: unexpected ${key}`);
			const at = target.slice(0, -1), empty = parent && typeof parent === "object" && !Array.isArray(parent) && !Object.keys(parent).length;
			if (at.length && (parent === null || empty) && fieldAt(body, at) === undefined)
				place(body, at.slice(0, -1), { [at.at(-1)]: parent === null ? null : {} });
		} else if (reference && Object.hasOwn(changes, key)) continue;
		else if (reference && Number.isSafeInteger(value) && fieldAt(body, target) === String(value))
			place(body, target.slice(0, -1), { [target.at(-1)]: value });
		else if (!jsonEqual(fieldAt(body, target), value)) throw new Error(`operation.wire: changed spelling of ${key}`);
		else if (Object.hasOwn(changes, key) && Object.hasOwn(spellings, key))
			place(body, target.slice(0, -1), { [target.at(-1)]: spellings[key] });
	}
	if (wire.version) {
		const [source, target] = wire.version, version = fieldAt(original, source);
		if (version !== undefined) {
			if (!Number.isSafeInteger(version) || version <= 0) throw new Error("operation.wire: invalid version");
			place(body, [], { [target]: version });
		}
	}
}

/** A fragment's fields with nulls, absences and the raw spellings of unchanged values; adds the written keys to `emitted`. */
function restore(scope, fragment, row, emitted) {
	const fields = structuredClone(fragment.fields);
	for (const leaf of scope.leaves) {
		const { key, steps } = leaf;
		const value = row.values[key];
		if (leaf.null && (value === null || isUnknown(value)) && (value === null) === (leaf.null === "absent"))
			place(fields, steps.slice(0, -1), { [steps.at(-1)]: null });
		const parent = steps.slice(0, -1).reduce((obj, k) => obj?.[k], fields), name = steps.at(-1);
		if (!parent || !Object.hasOwn(parent, name)) continue;
		if (isAbsent(parent[name])) { delete parent[name]; continue; }
		if (key && emitted) emitted.add(key);
		if (key && Object.hasOwn(row.raw, key) && jsonEqual(row.before[key], value)) parent[name] = structuredClone(row.raw[key]);
	}
	prune(fields);
	return fields;
}

/** One writer's document from `rows`, parents before the elements nested in them. */
async function materialize(effects, writer, rows, handle, emitted) {
	const scopes = [...writer.scopes].sort((a, b) => a.steps.filter(s => s.each).length - b.steps.filter(s => s.each).length
		|| (writer.csv ? 0 : a.steps.length - b.steps.length));
	const elements = new Map(), paths = new Map();
	const document = writer.csv || scopes.some(scope => typeof scope.steps[0] === "object") ? [] : {};
	for (const scope of scopes) {
		paths.set(scope.name, scope.steps);
		const inputs = [];
		for (const h of [...rows.keys()].sort()) {
			const row = rows.get(h);
			if (row.type !== scope.type) continue;
			const value = { "@handle": h };
			for (const [slot, v] of Object.entries(row.values)) if (v !== null && !isUnknown(v)) value[slot] = v;
			inputs.push({ value, location: "/" + scope.name + "/" + h });
		}
		const result = await run(effects, scope.project, inputs);
		if (result.ledger.length) throw new Error("operation.body: incomplete write");
		for (const fragment of result.value) {
			const fields = restore(scope, fragment, rows.get(fragment.handle), fragment.handle === handle ? emitted : null);
			if (writer.csv) {
				document.push(Object.fromEntries((writer.columns ?? Object.keys(fields)).map(k => [k, Object.hasOwn(fields, k) ? fields[k] : ""])));
				continue;
			}
			const parent = scope.parent ? elements.get(scope.parent + "/" + fragment.parent) : document;
			if (!parent) throw new Error("operation.body: parent missing");
			const relative = scope.steps.slice(paths.get(scope.parent)?.length ?? 0);
			elements.set(scope.name + "/" + fragment.handle, place(parent, relative, fields));
		}
	}
	const path = writer.at?.path;
	if (typeof path?.[0] === "string" && !Array.isArray(document))
		place(document, path.slice(0, -1), { [path.at(-1)]: await run(effects, clock) });
	return document;
}

// -----------------------------------------------------------------------------
//
// HIGH-LEVEL API
//
// -----------------------------------------------------------------------------

/** Decode each scope once, keeping function implementations local to the binding. */
export function loadWriter(data, implementations) {
	const registry = new Registry().declareSlots(data.slots);
	registerFunctions(registry, data, implementations);
	const scopes = data.scopes.map(scope => {
		const projection = project(registry.decode(scope.shape), registry.decode(scope.template));
		const steps = scope.steps[0]?.root ? scope.steps.slice(1) : scope.steps;
		return { ...scope, steps, project: namedStage(scope.name + "FragmentsProject", collect(each(projection, Policy.Drop))) };
	});
	return { ...data, scopes };
}

/** The request body `writers` give for `records` with `changes` applied to `handle`; a change no writer encodes is refused. */
export async function writeBody(effects, writers, records, handle, changes) {
	const rows = new Map(), emitted = new Set(), body = {};
	for (const [key, row] of records)
		rows.set(key, { ...row, before: row.values, values: key === handle ? { ...row.values, ...changes } : row.values });
	const documents = [];
	for (const writer of writers) documents.push(await materialize(effects, writer, rows, handle, emitted));
	for (const writer of writers) for (const scope of writer.scopes) {
		if (scope.type !== rows.get(handle).type) continue;
		for (const { key } of scope.leaves) if (Object.hasOwn(changes, key) && !emitted.has(key))
			throw new Error("operation.body: cannot encode " + key);
	}
	if (documents.length === 1) return documents[0];
	for (const doc of documents) {
		if (Array.isArray(doc) || Object.keys(doc).some(key => Object.hasOwn(body, key))) throw new Error("operation.body: overlapping bindings");
		place(body, [], doc);
	}
	return body;
}

// EOF
