/**
 * Module: writing — spec-06 body projections and spec-10 originals matched by source handle and slot, the part of
 * `integrations/hexa/writing.py` that operations need.
 */

import { Policy, collect, each, project } from "hexa/combinators.js";
import { run } from "hexa/runtime.js";
import { decode, errors, reshape, slot } from "hexa/shapes.js";
import { Registry } from "./program.js";
import { named, namedStage, registerFunctions } from "./stages.js";
import { canonicalNumber, compareDecimals, decimalParts, isAbsent, isUnknown, jsonEqual } from "./values.js";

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

/** Copy a fresh document and fill only the defaults declared for this projection. */
export function withDefaults(row, defaults) {
	const result = structuredClone(row);
	for (const [path, fallback] of defaults ?? [])
		if (fieldAt(row, path) == null) place(result, path.slice(0, -1), { [path.at(-1)]: fallback });
	return result;
}

/** Share the read side of a document binding without exposing the request template. */
export function documentProjection(operation) {
	for (const [name, entry] of Object.entries(operation.slots)) slot(name, decode(entry.shape));
	const read = decode(operation.read), fields = decode(operation.fields);
	return { fields, project: row => reshape(read, fields, row) };
}

/** Bind an open document projection once. Apply edits only to a caller-owned draft. */
export function documentUpdate(operation) {
	if (operation.effect !== "update") throw Error("Expected a document update");
	const { fields, project } = documentProjection(operation), body = decode(operation.body);
	const { paths, replace, collapse, invalidate, reconcile } = operation;
	const set = (row, path, value) => place(row, path.slice(0, -1), { [path.at(-1)]: value });
	return {
		project,
		apply(target, edits, previous) {
			const patch = reshape(fields, body, edits);
			for (const key of Object.keys(edits)) {
				const path = paths[key], value = fieldAt(patch, path);
				if (value === undefined) throw Error(`Missing document assignment: ${key}`);
				if (value === null && collapse.includes(key)) set(target, path.slice(0, -1), null);
				else if (replace.includes(key)) set(target, path.slice(0, -1), { [path.at(-1)]: value });
				else set(target, path, value);
				if (invalidate[key] && !jsonEqual(value, previous[key])) set(target, invalidate[key], null);
			}
		},
		comparable(row, confirming = false) {
			const result = withDefaults(row, reconcile.defaults);
			for (const path of reconcile.ignore ?? []) set(result, path, null);
			for (const key of reconcile.decimals ?? []) {
				const path = paths[key], value = fieldAt(row, path);
				if (reconcile.confirmOnly && !confirming) continue;
				if (value != null) set(result, path, canonicalNumber(String(value)));
				else if (reconcile.nullMissing && fieldAt(row, path.slice(0, -1)) != null) set(result, path, null);
			}
			for (const path of reconcile.unordered ?? []) fieldAt(result, path).sort();
			return result;
		},
	};
}

/** Match the one server-generated key without relying on response order. */
export function assignedId(wanted, saved, key = "id") {
	const existing = new Set(wanted.map(row => row[key]));
	const added = saved.filter(row => !existing.has(row[key]));
	const pending = wanted.filter(row => row[key] === null);
	if (added.length !== 1 || pending.length !== 1) return null;
	return pending[0][key] = added[0][key];
}

/** Convert a checked decimal to exact fixed-point units, without rounding. */
export function decimalUnits(text, scale) {
	const { coefficient, exponent, negative } = decimalParts(text);
	return (negative ? -coefficient : coefficient) * 10n ** BigInt(scale + exponent);
}

/** Compile the read-back projection for base minus a linked sum at fixed precision. */
function differenceProjection({ parent, child, base, sum, link, result, scale, when, number }, key) {
	const applies = decode(when), decimal = decode(number);
	function units(value) {
		const text = String(value ?? 0);
		if (errors(text, decimal).length) throw Error("Invalid aggregate input");
		return decimalUnits(text, scale);
	}
	function totals(data, ids) {
		const sums = new Map();
		for (const row of data[child]) {
			const id = row[link];
			if (ids.has(id)) sums.set(id, (sums.get(id) ?? 0n) + units(row[sum]));
		}
		return sums;
	}
	return (before, expected) => {
		const previous = new Map(before[parent].map(row => [row[key], row]));
		const rows = expected[parent].filter(row => !errors(row, applies).length);
		const ids = new Set(rows.map(row => row[key]).filter(id => id != null));
		const prior = totals(before, ids), current = totals(expected, ids);
		for (const row of rows) {
			const id = row[key], old = previous.get(id), total = current.get(id) ?? 0n;
			const amount = units(row[base]);
			if (old && (old[base] == null) === (row[base] == null) && units(old[base]) === amount &&
				(prior.get(id) ?? 0n) === total) continue;
			const value = amount - total;
			const digits = String(value < 0n ? -value : value).padStart(scale + 1, "0");
			row[result] = (value < 0n ? "-" : "") + (scale ? `${digits.slice(0, -scale)}.${digits.slice(-scale)}` : digits);
		}
	};
}

/** Plan one edit against a fresh replacement document, keeping derived effects out of the payload. */
export function replacementDocument(plan, groups) {
	const { key, owner, lists, difference } = plan;
	const predict = differenceProjection(difference, key);
	const unique = rows => new Set(rows.map(row => row[key])).size === rows.length;
	const linked = (rows, value) => value == null || rows.some(row => row[key] === value);
	function comparable(group, row) {
		const value = group.writer.comparable(row);
		for (const field of plan.ignoreRow) delete value[field];
		if (value[difference.result] != null) value[difference.result] = canonicalNumber(String(value[difference.result]));
		return JSON.parse(JSON.stringify(value, (_, item) => item ?? undefined));
	}
	function rest(data, selected, ignore) {
		const other = Object.fromEntries(Object.entries(data).filter(([name, value]) => value != null && !ignore.includes(name)));
		const group = groups[selected], item = group?.item;
		if (item) other[selected] = data[selected].map(row => ({ ...row, [item]: comparable(group, row[item]) }));
		return other;
	}
	return {
		valid(data, ownerId) {
			return plan.empty.every(name => !data[name].length) && lists.every(name => {
				const rows = data[name], group = groups[name];
				return unique(rows) && rows.every(row => row[owner] === ownerId &&
					(group.checkLinks ?? []).every(field => linked(data[group.references[field]], row[field])));
			});
		},
		plan(data, ownerId, { collection, id, fields, remove }, external) {
			const group = groups[collection], payload = structuredClone(data);
			const rows = group.item ? payload[collection].map(row => row[group.item]) : payload[collection];
			const row = group.root ? payload : rows.find(item => item[key] === id);
			if (id !== null && !row) return { missing: true };
			if (remove) {
				rows.splice(rows.indexOf(row), 1);
				for (const [child, link] of Object.entries(group.cascade ?? {}))
					payload[child] = payload[child].filter(item => item[link] !== id);
			} else {
				for (const [field, source] of Object.entries(group.references))
					if (!linked(external[source] ?? payload[source], fields[field])) return { error: plan.missingReference };
				const target = row ?? { [key]: null, [owner]: ownerId, ...group.create };
				const previous = row && comparable(group, row);
				group.writer.apply(target, row ? fields : { ...group.initial, ...fields });
				if (group.required && !target[group.required]) return { error: plan.missingRequired };
				if (!row) rows.push(target);
				else if (jsonEqual(previous, comparable(group, target))) return { expected: data };
			}
			if (group.index && (remove || !row)) rows.forEach((item, i) => { item[group.index] = i; });
			const expected = structuredClone(payload);
			predict(data, expected);
			return { expected, payload, collection };
		},
		confirm({ expected, collection }, data, shared, before, after) {
			if (shared && (!shared.every(field => jsonEqual(expected[field] ?? null, after[field] ?? null)) ||
				!jsonEqual(rest(before, null, shared), rest(after, null, shared)))) return null;
			for (const name of lists) {
				const sorted = rows => rows.map(row => comparable(groups[name], row)).sort((a, b) => a[key] - b[key]);
				const wanted = expected[name].map(row => ({ ...row })), saved = data[name];
				if (wanted.length !== saved.length || !unique(saved)) return null;
				if (wanted.some(row => row[key] === null) && !assignedId(wanted, saved, key)) return null;
				if (!jsonEqual(sorted(wanted), sorted(saved))) return null;
			}
			const ignore = [...lists, ...plan.ignore];
			return jsonEqual(rest(expected, collection, ignore), rest(data, collection, ignore)) ? {} : null;
		},
	};
}

/** Predict a dependent record without authorizing a second write. Check raw triggers
 * before conversion, and refuse any difference outside the declared edit set. */
export function linkedProjection(spec, conversions) {
	for (const [name, entry] of Object.entries(spec.source.slots)) slot(name, decode(entry.shape));
	const read = decode(spec.source.read), fields = decode(spec.source.fields), target = documentUpdate(spec.target);
	const joins = Object.entries(spec.joins).map(([name, join]) => ({
		...join, name, when: join.when && decode(join.when), require: join.require && decode(join.require),
	}));
	const same = (left, right) => jsonEqual(left ?? null, right ?? null);
	const client = decode(spec.client);
	return (data, original, edits) => {
		const context = {};
		for (const join of joins) {
			let selected, best;
			for (const row of data[join.rows]) {
				if (row[spec.foreignKey] !== original[spec.key] || join.when && errors(row, join.when).length) continue;
				if (join.maximum) {
					const raw = String(row[join.maximum] ?? join.fallback);
					if (!conversions[join.numeric](raw)) return { invalid: true };
					const rank = decimalParts(raw);
					if (best && compareDecimals(rank, best) <= 0) continue;
					best = rank;
				} else if (selected && (!join.order || !(row[join.order] < selected[join.order]))) continue;
				selected = row;
			}
			context[join.name] = selected?.[join.value] ?? null;
			if (join.require && errors(context[join.name], join.require).length) return { row: original };
		}
		if (errors(original, client).length) return { invalid: true };
		const inputs = reshape(read, fields, context), before = target.project(original);
		const converted = key => {
			const raw = inputs[spec.derive?.[key] ?? key] ?? null;
			return spec.convert[key] ? conversions[spec.convert[key]](raw) : raw;
		};
		const differs = key => !same(before[key], converted(key));
		if (spec.always.some(differs)) return { conflict: true };
		if (!spec.trigger.some(key => spec.presence?.[key]
			? fieldAt(context, spec.presence[key]) != null || before[key] != null
			: !same(before[key], inputs[key]))) return { row: original };
		if (spec.onChange?.some(differs)) return { conflict: true };
		const changes = {};
		for (const key of Object.keys(spec.target.paths)) {
			const value = converted(key);
			if (same(before[key], value)) continue;
			if (spec.writable ? !spec.writable.includes(key) : !Object.hasOwn(edits, spec.derive?.[key] ?? key))
				return { conflict: true };
			if (spec.protect?.[key] && fieldAt(original, spec.protect[key]) != null) return { protected: key };
			changes[key] = value;
		}
		const row = structuredClone(original);
		target.apply(row, changes, before);
		return { row, watched: spec.watch && [before[spec.watch], target.project(row)[spec.watch]] };
	};
}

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

/** Confirm assigned and carried leaves against a fresh document, excluding the server's version. */
export function confirmWire(wire, before, after, changes) {
	const pending = new Set(Object.keys(changes));
	for (const [key, source, , nullable] of wire.leaves) {
		const read = row => nullable && fieldAt(row, source.slice(0, -1)) === null ? null : fieldAt(row, source);
		const expected = pending.delete(key) ? changes[key] : read(before);
		const saved = read(after);
		if (expected === saved) continue;
		if (typeof expected === "string" && typeof saved === "string" && wire.numbers.includes(key)) {
			if (canonicalNumber(expected) === canonicalNumber(saved)) continue;
		}
		if (!jsonEqual(expected, saved)) return false;
	}
	return !pending.size;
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
