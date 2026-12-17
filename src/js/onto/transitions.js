/** Module: transitions — plan one command and reconcile its effects across source reads. */
import { decode, errors, reshape, slot } from "hexa/shapes.js";
import { responseValue, writeRequest } from "./requests.js";
import { jsonEqual, valueKey } from "./values.js";
import { checkedProjection, documentUpdate, withDefaults } from "./writing.js";

function copyValue(row, path, spec, values) {
	if (!path.length) {
		if (spec.match) {
			if (row[spec.key] === values[spec.match])
				for (const field of spec.fields) row[field] = values[field];
		} else if (values[spec.members].includes(row[spec.key])) row[spec.field] = values[spec.value];
		return;
	}
	const [step, ...rest] = path;
	if (step === "*") for (const item of row) copyValue(item, rest, spec, values);
	else copyValue(row[step], rest, spec, values);
}

function bindAssigned(spec, shape, expected, after, keys) {
	const select = snapshot => responseValue(snapshot, spec.list).filter(row => responseValue(row, spec.key) === keys[spec.match]);
	const wanted = select(expected), saved = select(after);
	if (wanted.length !== 1 || saved.length !== 1) return false;
	const value = responseValue(saved[0], spec.field);
	if (errors(value, shape).length) return false;
	const path = spec.field.split("."), field = path.pop();
	path.reduce((row, step) => row[step], wanted[0])[field] = value;
	return true;
}

// Tuple positions are allowed only on trusted stage paths, never supplied by an edit.
export const stageValue = (value, path) => path.split(".").reduce((row, field) =>
	Array.isArray(row) && /^\d+$/.test(field) ? row[field] : responseValue(row, field), value);

/** Bind a checked wave of reads, including keys for later stages. */
export function bindStage(stage) {
	for (const [name, entry] of Object.entries(stage.slots)) slot(name, decode(entry.shape));
	const { compare, select } = stage, check = decode(stage.check);
	const exclude = stage.exclude && decode(stage.exclude);
	const equal = Object.entries(stage.equal ?? {}), bindings = Object.entries(stage.bind ?? {});
	const members = (stage.members ?? []).map(rule => ({ ...rule, match: Object.entries(rule.match ?? {}) }));
	const match = select && decode(select.match), shape = select && decode(select.shape);
	return async (before, keys, read) => {
		if (stage.when && !Object.hasOwn(keys, stage.when)) return;
		Object.assign(before, await read(stage.reads, keys));
		const snapshot = { ...before, keys };
		if (errors(snapshot, check).length || exclude && !errors(snapshot, exclude).length ||
			equal.some(([left, right]) => !jsonEqual(stageValue(snapshot, left), stageValue(snapshot, right))))
			throw Error("Mismatched transition reads");
		for (const rule of members) {
			const rows = responseValue(snapshot, rule.rows);
			if (rule.order) rows.sort((a, b) => stageValue(a, rule.order) - stageValue(b, rule.order));
			const ids = rule.key ? rows.map(row => stageValue(row, rule.key)) : rows;
			for (const child of rule.children ?? []) {
				const seen = new Set(), values = [], match = Object.entries(child.match ?? {});
				for (const [i, row] of rows.entries()) {
					const items = responseValue(row, child.list);
					if (child.order) items.sort((a, b) => a[child.order] - b[child.order]);
					if (!child.unique) seen.clear();
					for (const item of items) {
						if (seen.has(item[child.key]) || item[child.parent] !== ids[i] ||
							match.some(([field, key]) => item[field] !== keys[key])) throw Error("Invalid nested membership");
						seen.add(item[child.key]);
						if (child.against) values.push(item[child.field]);
					}
				}
				if (child.against && !jsonEqual(values.sort(), [...stageValue(snapshot, child.against)].sort()))
					throw Error("Incomplete nested membership");
			}
			if (rule.index && rows.some((row, index) => stageValue(row, rule.index) !== index)) throw Error("Invalid member order");
			if (rule.increasing && rows.some((row, i) => i && !(row[rule.increasing] > rows[i - 1][rule.increasing])))
				throw Error("Invalid member sequence");
			if (rule.pair) {
				const source = stageValue(snapshot, rule.pair.rows);
				const paired = new Map(source.map(row =>
					[stageValue(row, rule.key), stageValue(row, rule.pair.field)]));
				if (paired.size !== source.length || paired.size !== rows.length || rows.some((row, i) => !paired.has(ids[i]) ||
					paired.get(ids[i]) !== stageValue(row, rule.pair.field))) throw Error("Mismatched linked identities");
			}
			if (rule.reference) {
				const allowed = new Set(stageValue(snapshot, rule.reference.against));
				if (rows.some(row => !allowed.has(stageValue(row, rule.reference.field)))) throw Error("Unknown member reference");
			}
			if (rule.required && !rows.length || new Set(ids).size !== rows.length ||
				rule.count && stageValue(snapshot, rule.count) !== rows.length ||
				rule.subset && ids.some(id => !stageValue(snapshot, rule.subset).includes(id)) ||
				rule.linked && rows.some((row, i) => stageValue(row, rule.linked) !== ids[i]) ||
				rule.against && !jsonEqual([...ids].sort(), [...stageValue(snapshot, rule.against)].sort()) ||
				rows.some(row => rule.match.some(([field, key]) => responseValue(row, field) !== keys[key])))
				throw Error("Invalid transition members");
			if (rule.bind) keys[rule.bind] = ids;
		}
		for (const [key, path] of bindings) keys[key] = responseValue(snapshot, path);
		if (compare) {
			const actual = stageValue(snapshot, compare.rows).map(row => compare.fields
				? Object.fromEntries(Object.entries(compare.fields).map(([key, path]) => [key, stageValue(row, path)]))
				: row[compare.field]);
			const expected = responseValue(snapshot, compare.against);
			if (!(compare.unordered ? jsonEqual(actual.map(valueKey).sort(), expected.map(valueKey).sort()) : jsonEqual(actual, expected)))
				throw Error("Mismatched transition members");
		}
		if (select) {
			const matches = responseValue(snapshot, select.rows).filter(row => !errors({ keys, row }, match).length);
			if (matches.length !== 1) throw Error("Expected one related record");
			const value = responseValue(matches[0], select.field);
			if (errors(value, shape).length) throw Error("Invalid related key");
			keys[select.bind] = value;
			for (const [key, path] of Object.entries(select.also ?? {})) keys[key] = responseValue(matches[0], path);
		}
	};
}

/** Bind a transition with optional dependent confirmation reads. */
export function bindOperation(op) {
	if (op.effect !== "transition" || op.request.method !== "POST" && !(op.commandGet && op.request.method === "GET"))
		throw Error("Invalid source transition");
	for (const [name, entry] of Object.entries(op.slots)) slot(name, decode(entry.shape));
	const writer = documentUpdate(op.update), input = decode(op.input), template = decode(op.template);
	const check = op.check && decode(op.check), assigned = op.assigned && decode(op.assigned.shape);
	const replyShape = op.reply && decode(op.reply);
	const generated = Object.entries(op.generated).map(([key, rule]) => [key, rule.path, decode(rule.shape)]);
	const stages = (op.confirmStages ?? []).map(bindStage);
	const verifyChild = op.append?.verify && bindStage(op.append.verify);
	const defaults = (op.defaults ?? []).map(path => [path.split("."), null]);
	const insertDefaults = (op.insertDefaults ?? []).map(path => [path.split("."), null]);
	const comparable = row => {
		if (!defaults.length && !op.decimals && !op.decimalFields) return row;
		const result = withDefaults(row, defaults);
		for (const path of op.decimals ?? []) {
			const values = stageValue(result, path);
			for (const key of Object.keys(values)) trimScale(values, key);
		}
		for (const path of op.decimalFields ?? []) {
			const parts = path.split("."), key = parts.pop();
			trimScale(stageValue(result, parts.join(".")), key);
		}
		return result;
	};
	const preserve = snapshot => Object.fromEntries(op.preserve.map(name =>
		[name, op.project?.[name] ? responseValue(snapshot[name], op.project[name]) : snapshot[name]]));
	return (before, args, file, read, bytes) => {
		const request = writeRequest(args.external && op.external ? op.external : op.request, args);
		for (const field of op.optional ?? []) if (Object.hasOwn(args, field)) request.body[field] = args[field];
		const started = Date.now();
		if (op.upload || op.multipart) {
			const metadata = op.upload ? String(args[op.upload.metadata]) : JSON.stringify(request.body);
			request.body = new FormData();
			request.body.set("metadata", metadata);
			request.body.set("file", file);
		}
		return {
			request, requiresReply: !!replyShape,
			/** Project declared assignments before sending a replacement document. */
			project() {
				const expected = structuredClone(preserve(before));
				writer.apply(expected, reshape(input, template, args));
				return expected;
			},
			async confirm(reply, identities = {}) {
				if (replyShape && errors(reply, replyShape).length) return null;
				const keys = { ...args }, after = await read(null, keys);
				if (op.upload?.replyKey) keys[op.upload.replyKey] = reply;
				if (op.insert) {
					const { list, key, replyPath, replace } = op.insert;
					const prior = stageValue(before, list), ids = new Set(prior.map(row => stageValue(row, key)));
					const rows = stageValue(after, list), fresh = rows.filter(row =>
						replace ? stageValue(row, key) === keys[replace] : !ids.has(stageValue(row, key)));
					if (fresh.length !== 1) return null;
					after.added = fresh[0];
					if (replace) {
						const original = prior.filter(row => stageValue(row, key) === keys[replace]);
						if (original.length !== 1) return null;
						const { preserve, fields } = op.insert;
						const unchanged = row => Object.fromEntries(Object.entries(preserve ? row[preserve] : row).filter(([k]) => !fields.includes(k)));
						if (!jsonEqual(unchanged(original[0]), unchanged(after.added))) return null;
					}
					rows.splice(rows.indexOf(after.added), 1);
					if (replyPath && (op.insert.requireReply || identities.success) &&
						!jsonEqual(stageValue(after, replyPath), reply)) return null;
					if (insertDefaults.length) after.added = withDefaults(after.added, insertDefaults);
					for (const path of op.numeric ?? []) {
						const parts = path.split("."), key = parts.pop();
						const row = stageValue(after.added, parts.join("."));
						if (typeof row[key] === "string" && /^\d+$/.test(row[key])) row[key] = Number(row[key]);
					}
				}
				for (const [key, path, shape] of generated) {
					const value = path.reduce((row, step) => row?.[step], after);
					if (errors(value, shape).length) return null;
					if (key === op.identity) {
						if (Object.hasOwn(identities, key) && identities[key] !== value) return null;
						identities[key] = value;
					}
					if (op.clock?.[key] != null) {
						const previous = path.reduce((row, step) => row?.[step], before);
						const recorded = Date.parse(value), skew = op.clock[key];
						const [past, future] = Array.isArray(skew) ? skew : [skew, skew];
						if (!(recorded > (typeof previous === "string" ? Date.parse(previous) : -Infinity) &&
							recorded >= started - past && recorded <= Date.now() + future)) return null;
					}
					keys[key] = value;
				}
				const expected = structuredClone(preserve(before));
				if (op.insert?.replace) {
					const { list, key, replace } = op.insert, rows = stageValue(expected, list);
					rows.splice(rows.findIndex(row => stageValue(row, key) === keys[replace]), 1);
				}
				if (op.assigned && !bindAssigned(op.assigned, assigned, expected, after, keys)) return null;
				const related = op.related ? await read(op.related, keys) : {};
				if (op.mirror && !jsonEqual(responseValue(related, op.mirror.from), keys[op.mirror.value])) return null;
				let added;
				if (op.append) {
					const { list, key } = op.append, prior = stageValue(before, list), rows = stageValue(after, list);
					const ids = new Set(prior.map(row => stageValue(row, key)));
					const known = row => ids.has(stageValue(row, key));
					const fresh = rows.filter(row => !known(row));
					const skip = op.append.unless && prior.some(row => Object.entries(op.append.unless)
						.every(([field, arg]) => stageValue(row, field) === keys[arg]));
					if (fresh.length !== (skip ? 0 : 1) || !jsonEqual(rows.filter(known), prior)) return null;
					[added] = fresh;
					if (added && verifyChild) await verifyChild({ child: added, added: after.added }, keys, read);
					if (op.append.mirror) {
						if (added[key] !== after.added[op.insert.key] || !jsonEqual(stageValue(added, op.append.mirror), after.added)) return null;
						rows.splice(rows.indexOf(added), 1);
					}
				}
				if (check && errors({ keys, after, related, added }, check).length) return null;
				writer.apply(expected, reshape(input, template, keys));
				for (const path of op.omitNull ?? []) {
					const parts = path.split("."), key = parts.pop(), row = stageValue(expected, parts.join("."));
					if (row[key] === null) delete row[key];
				}
				// Detail reads can still return the predicted tombstone after it leaves the list.
				if (op.removal) related.removed = expected.selected;
				if (op.removal && !after.selected) {
					const rows = stageValue(expected, op.removal), index = rows.indexOf(expected.selected);
					if (index < 0) return null;
					rows.splice(index, 1);
					expected.selected = null;
				}
				for (const path of op.copies?.paths ?? []) copyValue(expected, path, op.copies, keys);
				if (!jsonEqual(comparable(expected), comparable(preserve(after)))) return null;
				const context = op.insert ? { ...related, before, added: after.added, reply } : related;
				for (const stage of stages) await stage(context, keys, read);
				if (op.upload && !op.upload.replyKey) {
					if (op.upload.fresh && stageValue(before, op.upload.fresh) === stageValue(after, op.upload.fresh)) return null;
					const [source, saved] = await Promise.all([file.arrayBuffer(), bytes(op.upload.verify, keys)]);
					const stored = new Uint8Array(saved);
					if (source.byteLength !== stored.length || !new Uint8Array(source).every((byte, i) => byte === stored[i])) return null;
				}
				return Object.fromEntries(Object.entries(op.result ?? {}).map(([key, argument]) => [key, keys[argument]]));
			},
		};
	};
}

function trimScale(row, key) {
	const value = row[key];
	if (typeof value === "string" && /^-?\d+\.\d+$/.test(value)) row[key] = value.replace(/0+$/, "").replace(/\.$/, "");
}

/** Render only catalogue reads and expand keyed collections in original order. */
export function transitionReads(plan, readJson, shapes, confirm) {
	const fetch = async (name, args) => {
		let answer = await readJson(writeRequest(plan.reads[name], args));
		const projection = plan.projectReads?.[name];
		if (projection) {
			const fields = {};
			for (const [key, path] of Object.entries(projection)) {
				const value = stageValue(answer, path);
				if (value !== undefined) fields[key] = value;
			}
			answer = fields;
		}
		if (shapes && errors(answer, shapes[name]).length) throw Error(`Invalid transition read: ${name}`);
		return answer;
	};
	return async (names, args) => Object.fromEntries(await Promise.all((names ?? confirm).map(async name => {
		if (!plan.each?.[name]) return [name, await fetch(name, args)];
		const [[list, parameter]] = Object.entries(plan.each[name]);
		return [name, await Promise.all(args[list].map(id => fetch(name, { ...args, [parameter]: id })))];
	})));
}

/** Resolve a closed choice or its bounded, non-reserved free-text alternative. */
export function choiceArgument({ field, other, arguments: projections }) {
	const preset = checkedProjection(projections.preset), custom = checkedProjection(projections.custom);
	return input => {
		if (input[field] !== other.value) return preset(input);
		const value = input[other.text].trim();
		if (value.length > other.limit || other.reserved.includes(value)) return null;
		return custom({ ...input, [other.text]: value });
	};
}

/** Bind dependent choices to the checked record, tenant and enabled features. */
function transitionForm(plan) {
	const spec = plan.workflow, { primary, dependent, label } = spec;
	const project = primary && checkedProjection(spec.arguments);
	if (primary) return async (before, keys, host) => {
		const row = stageValue(before, spec.record), unset = row[primary.field] == null;
		const values = [...primary.values];
		if (unset && stageValue(await host.settings(), primary.feature) === true) values.push(...primary.extra);
		const options = Object.hasOwn(dependent.tenants, host.tenant) ? dependent.tenants[host.tenant] : dependent.values;
		return { version: [...plan.initial.reads.map(key => before[key]), values, options],
			display: { [primary.options]: unset ? values : [], [dependent.options]: options },
			arguments(input) {
				const next = input[primary.field] ?? row[primary.field];
				return project({ input, primary: next, dependent: next === dependent.when
					? input[dependent.field] ?? row[dependent.field] ?? dependent.default : dependent.default });
			} };
	};
	if (label) return (before, keys) => {
		const row = stageValue(before, label.rows).find(item => item[label.key] === keys[label.match]);
		return { display: { [label.output]: label.fields.map(key => row[key]).filter(Boolean).join(" ") } };
	};
	if (spec.other) {
		const project = choiceArgument(spec);
		return before => ({ display: {}, version: stageValue(before, spec.snapshot), arguments: project });
	}
	throw Error("Missing transition projection");
}

/** Bind a trusted catalogue once. Each attempt has its own arguments and generated identities. */
export function transitions(plan) {
	const describe = transitionForm(plan);
	const dispatch = checkedProjection(plan.dispatch);
	const operations = new Map(Object.entries(plan.operations).map(([key, op]) => [key, bindOperation(op)]));
	const stages = [plan.initial, ...plan.stages ?? []].map(bindStage);
	const shapes = Object.fromEntries(Object.entries(plan.shapes).map(([key, shape]) => [key, decode(shape)]));
	const edit = decode(plan.edit);
	const choices = Object.entries(plan.choices ?? {}).map(([field, rule]) =>
		({ field, options: rule.options, when: rule.when && decode(rule.when) }));
	const multipart = Object.values(plan.operations).some(op => op.upload);
	return async (host, keys, present) => {
		const read = transitionReads(plan, host.readJson, shapes, plan.confirm ?? plan.initial.reads);
		const bytes = (name, args) => host.bytes(writeRequest(plan.reads[name], args));
		const before = {};
		for (const stage of stages) await stage(before, keys, read);
		const options = await describe(before, keys, host);
		const version = plan.version ? plan.version.map(path => responseValue({ ...before, keys }, path)) : options.version;
		return {
			display: options.display, version, multipart,
			prepare(input) {
				let file;
				if (multipart) {
					file = input?.get("file");
					if (!(file instanceof File) || !file.size || input.getAll("file").length !== 1 ||
						input.getAll("version").length !== 1 || [...input.keys()].some(key => key !== "version" && key !== "file")) return null;
					input = { version: input.get("version") };
				}
				if (errors(input, edit).length) return null;
				for (const rule of choices) {
					const allowed = options.display[rule.options];
					const enabled = rule.when ? !errors(input, rule.when).length : allowed.length > 0;
					if (enabled ? !allowed.includes(input[rule.field]) : input[rule.field] !== null) return null;
				}
				const name = plan.workflow.select ? input[plan.workflow.select] : "default";
				const values = options.arguments ? options.arguments(input) : {};
				if (!values || !operations.has(name)) return null;
				const change = operations.get(name)(before, dispatch({ keys, edit: values }), file, read, bytes);
				return { version: input.version, ...change, async confirm(reply) {
					const result = await change.confirm(reply);
					return result && present ? present(result, reply, plan.operations[name]) : result;
				} };
			},
		};
	};
}

// EOF
