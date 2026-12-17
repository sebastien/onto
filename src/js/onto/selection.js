/** Module: selection — checked choices, membership changes and versioned state transitions. */
import { decode, errors } from "hexa/shapes.js";
import { creationCommand } from "./creation.js";
import { listRequestFor, requestFor, writeRequest } from "./requests.js";
import { bindOperation, bindStage, stageValue, transitionReads } from "./transitions.js";
import { canonicalNumber, jsonEqual, valueKey } from "./values.js";
import { documentPayload, documentUpdate, predicate, withDefaults } from "./writing.js";

const map = (fields, fn) => Object.fromEntries(Object.entries(fields).map(([key, value]) => [key, fn(value)]));
const project = (row, paths) => map(paths, path => path ? stageValue(row, path) : null);

export { predicate };

/** Qualify a source update against checked reads and reconcile its declared effects.
 * The source writer still owns the request; the transition only predicts read-back. */
export function checkedUpdate(spec, reads, write, convert, envelope) {
	const initial = bindStage(spec.initial), confirm = bindOperation(spec.effect), membership = spec.membership;
	const match = spec.select && predicate(spec.select.match);
	const gates = spec.guards.map(rule => [predicate(rule), rule.message]);
	const source = documentPayload(spec.source), merge = map(spec.merge ?? {}, documentPayload);
	const waves = stages => stages.map(stage => [stage, bindStage(stage)]);
	const inspect = waves(spec.inspect ?? []), prepare = waves(spec.prepare), verify = waves(spec.verify);
	const variants = spec.variants?.map(item => ({ ...item, matches: predicate(item.check) }));
	const defaults = spec.defaults?.map(path => [path.split("."), null]);
	const comparable = spec.compare ? convert[spec.compare] : value => value;
	return async (edit, fetch) => {
		const keys = { ...spec.constants, ...edit };
		const read = transitionReads({ reads, each: spec.each }, fetch);
		async function load(args) {
			const snapshot = {};
			await initial(snapshot, args, read);
			if (membership) snapshot.ids = [...args[membership.ids]].sort();
			if (match) {
				const rows = stageValue(snapshot, spec.select.rows).filter(row => match({ keys: args, row }));
				if (rows.length !== 1) return null;
				snapshot.selected = rows[0];
			}
			return snapshot;
		}
		async function check(stages, snapshot, args) {
			for (const [rule, run] of stages) {
				const scope = { ...args, ...project({ ...snapshot, keys: args }, rule.args ?? {}) };
				await run(snapshot, scope, read);
				for (const key of Object.keys(rule.bind ?? {})) args[key] = scope[key];
			}
		}
		const before = await load(keys);
		if (!before) return { result: "conflict" };
		try { await check(inspect, before, keys); }
		catch { return { result: "rejected" }; }
		for (const [test, message] of gates)
			if (!test({ ...before, keys })) return { result: "rejected", message };
		if (membership) {
			const id = keys[membership.member], { ids } = before;
			if (!jsonEqual(ids, [...edit.was].sort())) return { result: "conflict" };
			if (ids.includes(id) === edit.value) return { result: "unchanged" };
			keys.previous = edit.value ? null : String(id);
			keys.replacement = edit.value ? [...ids, id].sort() : ids.filter(key => key !== id);
		} else {
			let observed = stageValue(before, spec.observed);
			if (spec.missingIsNull) observed ??= null;
			if (spec.single && observed.length !== 1 || comparable(spec.single ? observed[0] : observed) !== comparable(edit.was))
				return { result: "conflict" };
		}
		if (variants) {
			const previous = variants.find(item => item.values.includes(edit.was));
			const next = variants.find(item => item.values.includes(edit.value));
			if (!previous || !next || !previous.matches(before)) return { result: spec.mismatch ?? "rejected" };
			Object.assign(keys, next.assign);
		}
		if (!membership && comparable(edit.was) === comparable(edit.value)) return { result: "unchanged" };
		if (spec.integer) {
			keys.wasId = Number(edit.was);
			keys.value = Number(edit.value);
			if (!Number.isSafeInteger(keys.value) || keys.value <= 0 || String(keys.value) !== edit.value) return { result: "rejected" };
		}
		if (spec.allowedBy && !keys[spec.allowedBy].includes(keys.value)) return { result: "rejected", message: spec.invalidChoice };
		if (spec.single) keys.replacement = [keys.value];
		try { await check(prepare, before, keys); }
		catch { return { result: "rejected", ...(spec.refusal && { message: spec.refusal }), ...(spec.refusalStatus && { status: spec.refusalStatus }) }; }
		const copies = project({ ...before, keys }, spec.copy ?? {});
		const row = source({ row: stageValue(before, spec.row), copies });
		const request = await write(row, keys, before);
		for (const [field, apply] of Object.entries(merge))
			request.body[field] = apply({ original: copies[field], edited: request.body[field] });
		Object.assign(keys, project(request.body, spec.outputs ?? {}));
		const change = confirm(before, { ...keys, body: request.body }, null, async (_, args) => {
			const after = await load(args);
			if (!after) throw Error("Missing selected record");
			await check(verify, after, args);
			return after;
		});
		if (envelope) {
			const projected = change.project();
			request.body = envelope({ ...defaults ? withDefaults(projected, defaults) : projected, keys, bound: request.body });
		}
		return { request, confirm: async () => !!await change.confirm() };
	};
}

function argumentsFrom(row, op) {
	return { ...project(row, op.copy),
		...map(op.present ?? {}, path => stageValue(row, path) != null),
		...map(op.omit ?? {}, ([path, fields]) => Object.fromEntries(Object.entries(stageValue(row, path))
			.filter(([key]) => !fields.includes(key)))) };
}

/** Bind one-field edits to their source documents, replacement requests and read-back snapshots. */
export function fieldChanges(plan, conversions) {
	const guards = map(plan.guards, predicate);
	for (const [name, [first, second, left, right]] of Object.entries(plan.equal ?? {}))
		guards[name] = row => guards[first](row) && guards[second](row) && jsonEqual(stageValue(row, left), stageValue(row, right));
	const reads = map(plan.reads, source => {
		const check = predicate(source.check);
		return async (keys, read) => {
			const data = await read(writeRequest(source.request, keys));
			for (const [key, defaults] of Object.entries(source.defaults ?? {})) data[key] = { ...defaults, ...data[key] };
			if (!check({ keys, data })) throw Error("Invalid source document");
			if (source.single) data[source.single] = data[source.single][0];
			return data;
		};
	});
	const writer = documentUpdate(plan.writer), link = plan.link && documentUpdate(plan.link);
	const mirror = plan.mirror && documentUpdate(plan.mirror);
	const operations = map(plan.operations, op => ({ ...op, check: op.check && bindStage(op.check) }));
	const fields = new Map();
	for (const spec of plan.fields) {
		const defaults = (spec.defaults ?? []).map(path => [path, null]);
		const normalize = defaults.length ? row => withDefaults(row, defaults) : row => row;
		fields.set(spec.control.key, { ...spec, normalize, base: decode(spec.base), value: decode(spec.value),
			options: spec.options && choiceList(spec.options), related: spec.related && bindStage(spec.related),
			operation: operations[spec.operation], source: spec.path.split(".")[0] });
	}
	const valueAt = (values, field) => values[field.control.key] ?? null;
	const eligible = (row, field) => !field.eligible || guards[field.eligible](row);
	const same = (field, a, b) => a === b || field.numeric && a != null && b != null &&
		!errors(a, field.value).length && !errors(b, field.value).length && canonicalNumber(a) === canonicalNumber(b);
	function parse(input) {
		const field = fields.get(input?.field);
		if (!field || Object.keys(input).length !== 3 || errors(input.was, field.base).length || errors(input.value, field.base).length)
			return null;
		if (field.raw && errors(input.value, field.value).length) return null;
		const value = typeof input.value === "string" ? conversions[field.convert](input.value) || null : input.value;
		return errors(value, field.value).length ? null : { field, value };
	}
	return {
		versioned: true, company: false, valid: input => !!parse(input),
		async prepare(input, keys, read) {
			keys = { ...keys, ...plan.keys };
			const load = async names => {
				const row = { keys };
				await Promise.all(names.map(async name => {
					try {
						row[name] = await reads[name](keys, read);
						const values = writer.project({ [name]: row[name] });
						for (const field of fields.values()) if (field.source === name && errors(valueAt(values, field), field.base).length)
							throw Error("Invalid source field");
					} catch (error) {
						if (input || !plan.reads[name].optional) throw error;
						delete row[name];
					}
				}));
				return row;
			};
			if (!input) {
				const row = await load(Object.keys(reads));
				const controls = [], values = writer.project(row);
				for (const field of fields.values()) {
					if (!eligible(row, field)) continue;
					const control = { ...field.control, value: valueAt(values, field) };
					if (field.options) {
						const choices = await field.options(keys, read, row).catch(() => []);
						if (!choices.length) continue;
						control.choices = choices.map(({ id, label }) => ({ key: String(id), label }));
					}
					controls.push(control);
				}
				return plan.display ? { ...project(row, plan.display), fields: controls } : controls;
			}
			const edit = parse(input);
			if (!edit) return { invalid: true };
			const { field, value } = edit, op = field.operation, before = await load(op.reads);
			if (!eligible(before, field)) return { blocked: true };
			const current = valueAt(writer.project(before), field);
			if (current !== input.was) return { result: "conflict" };
			if (field.restrictCurrent && errors(current, field.value).length) return { blocked: true };
			if (same(field, current, value)) return { result: "unchanged" };
			if (op.guard.some(name => !guards[name](before))) return { blocked: true };
			const expected = field.normalize(before);
			if (op.check || field.related) {
				const fetch = transitionReads({ reads: plan.related }, read), args = { ...keys, value };
				if (op.check) await op.check({}, args, fetch);
				if (field.related) {
					const related = {};
					await field.related(related, args, fetch);
					link.apply(expected, related);
				}
			}
			const edits = { [input.field]: value };
			writer.apply(expected, edits);
			if (op.draft?.some(name => !guards[name](expected))) return { blocked: true };
			const request = writeRequest(op.request, { ...keys, ...argumentsFrom(expected, op) });
			const mirrored = mirror && Object.hasOwn(plan.mirror.paths, input.field);
			if (mirrored) mirror.apply(expected, edits);
			return { request, async reconcile(status) {
				if (!op.simple && status === 409) return { result: "conflict" };
				if (status >= 400 && status < 500) return { result: "rejected", ...(!op.simple && { status }) };
				try {
					const after = field.normalize(await load(op.reads));
					const matches = same(field, valueAt(writer.project(after), field), value);
					if (matches && (field.numeric || value === null)) writer.apply(after, edits);
					if (matches && (!mirrored || jsonEqual(mirror.project(after)[input.field], value)) &&
						jsonEqual(after, expected)) return { result: "applied" };
					return { result: op.simple || status >= 200 && status < 300 ? "unconfirmed" : "uncertain" };
				} catch { return { result: op.simple ? "unconfirmed" : "uncertain" }; }
			} };
		},
	};
}

/** Project a keyed subset in bounded list reads, never joining an unsolicited or ambiguous row. */
export function keyedList(plan, reads, send) {
	const read = reads[plan.read], { size, ids } = read.list.parameters;
	const limit = Math.min(size.max, ids.limit);
	if (!Number.isSafeInteger(limit) || limit < 1) throw Error(`Invalid ${plan.read} batch limit`);
	const valid = predicate(plan.key), check = predicate(plan.check);
	const lists = map(plan.lists, spec => {
		const include = predicate(spec.filter);
		return row => (stageValue(row, spec.rows) ?? []).filter(include).map(item => stageValue(item, spec.value));
	});
	return async input => {
		const keys = [...new Set(input.filter(valid))], result = new Map();
		for (let at = 0; at < keys.length; at += limit) {
			const ids = keys.slice(at, at + limit);
			const { status, data } = await send(listRequestFor(read, { ...plan.parameters, ids, size: ids.length }));
			const rows = stageValue(data, plan.rows);
			if (status !== 200 || !Array.isArray(rows)) throw Error(`Could not read ${plan.read}`);
			for (const row of rows) {
				const id = stageValue(row, plan.id);
				if (!ids.includes(id)) continue;
				if (!check(row) || result.has(id)) throw Error(`Invalid or ambiguous ${plan.read} row`);
				result.set(id, { ...map(plan.fields, path => stageValue(row, path) ?? null), ...map(lists, select => select(row)) });
			}
		}
		return result;
	};
}

/** Bind dependent directory choices. Share identical reads only within this connection. */
export function choiceDirectory(reads, plans, send) {
	const cache = new Map();
	const lists = map(plans, plan => ({ choose: choiceList(plan), initial: plan.initial && bindStage(plan.initial) }));
	async function load(name, keys) {
		const request = writeRequest(reads[name], keys);
		if (!plans[name].cache) return send(request);
		const key = valueKey(request);
		if (!cache.has(key)) cache.set(key, send(request).catch(error => {
			cache.delete(key);
			throw error;
		}));
		return cache.get(key);
	}
	return async (name, args) => {
		const keys = { ...args }, { choose, initial } = lists[name];
		if (initial) {
			const before = {};
			for (const read of plans[name].initial.reads) before[read] = await load(read, keys);
			try { await initial(before, keys, () => ({})); }
			catch { return []; }
		}
		return (await choose(keys, send, await load(name, keys))).filter(row => row.label);
	};
}

/** Project only eligible choices, never the backing records. */
export function choiceList(spec, { allowRepeated = false } = {}) {
	const eligible = predicate(spec.filter);
	const occupied = spec.occupied && predicate(spec.occupied.filter);
	return async (keys, read, source = null) => {
		const page = spec.read ? await read(writeRequest(spec.read, keys)) : source;
		const rows = spec.rows ? stageValue(page, spec.rows) ?? spec.emptyRows : page;
		const taken = occupied && new Set(stageValue(page, spec.occupied.rows).filter(occupied)
			.map(row => stageValue(row, spec.occupied.key)));
		const choice = item => {
			if (!spec.label) return { id: item.id };
			const name = spec.label.map(key => item[key]).filter(Boolean).join(" ");
			return { id: item.id, label: (spec.trim === false ? name : name.trim()) || (spec.emptyLabel ? spec.emptyLabel + item.id : "") };
		};
		const result = [];
		for (const row of rows) {
			const item = spec.person ? stageValue(row, spec.person) : row;
			if (!eligible(spec.checkRow ? { keys, row } : { keys, item })) {
				if (spec.required) throw Error("Invalid choice row");
				continue;
			}
			if (taken?.has(item.id) || spec.exclude && item.id === keys[spec.exclude]) continue;
			result.push({ ...choice(item), ...project(row, spec.extra ?? {}) });
		}
		if (spec.fallback && result.length) {
			const current = stageValue(source, spec.fallback);
			if (!result.some(item => item.id === current.id)) result.unshift(choice(current));
		}
		if (!allowRepeated && new Set(result.map(item => item.id)).size !== result.length) throw Error("Ambiguous selection");
		return result;
	};
}

/** Bind local editor URLs and read-only projections. The host owns transport and credentials. */
export function sessionQueries(plan, reads, { local, send, principal, denied }) {
	const identity = predicate(plan.identity);
	const valid = value => Number.isSafeInteger(value) && identity(value);
	const routes = map(plan.routes, variants => async (...args) => {
		const route = variants.find(({ index, value }) => index === undefined ||
			(args[index] === undefined && value === false || args[index] === value));
		if (!route) throw Error("Unknown editor variant");
		if (route.index !== undefined) args.splice(route.index, 1);
		const query = route.query && args.length > route.keys.length ? args.pop() : undefined;
		if (args.length !== route.keys.length || !args.every((id, i) => valid(id) || id === 0 && route.keys[i] === route.implicit)
			|| query != null && !valid(query))
			throw Error("Invalid editor arguments");
		const suffix = query == null ? "" : `?${route.query}=${query}`;
		return local([route.path, ...args].join("/") + suffix, route.error);
	});
	const detail = plan.detail, accept = predicate(detail.accept), choices = choiceList(detail.options);
	async function load(key) {
		if (!valid(key)) throw Error(detail.message);
		const { status, data } = await send(requestFor(reads[detail.read], key));
		if (status !== 200 || !accept({ key, page: data })) throw Error(detail.message);
		return data;
	}
	const pages = map(plan.pages, spec => async (page, size, signal) => {
		const request = listRequestFor(reads[spec.read], { ...spec.parameters, page, size });
		return (await send(request, { signal })).data;
	});
	const totals = map(plan.totals, spec => async signal => {
		const read = reads[spec.read], user = principal();
		const results = await Promise.all(spec.series.map(async ({ filter }) => {
			if (filter && (!valid(user) || !Object.hasOwn(read.list.parameters, filter))) return "unavailable";
			const parameters = filter ? { ...spec.parameters, [filter]: user } : spec.parameters;
			try {
				const { status, data } = await send(listRequestFor(read, parameters), { signal });
				const total = status === 200 ? data?.[read.list.total] : null;
				return Number.isSafeInteger(total) && total >= 0 ? total : denied({ status }) ? "denied" : "unavailable";
			} catch (error) {
				signal?.throwIfAborted();
				return denied(error) ? "denied" : "unavailable";
			}
		}));
		if (!results.some(Number.isInteger)) return { status: results.every(v => v === "denied") ? "denied" : "unavailable", text: "" };
		return { status: results.every(Number.isInteger) ? "ok" : "partial",
			text: spec.series.map(({ label }, i) => `${label}: ${results[i]}`).join("\n") };
	});
	return { ...routes, ...pages, ...totals,
		[detail.count]: async key => stageValue(await load(key), detail.rows).length,
		[detail.choices]: async key => choices({}, null, await load(key)) };
}

/** Bind a directory and its commands. The directory is projected only for an unselected target. */
export function selectionCommands({ directory, ...plans }, conversions) {
	const choices = choiceList(directory);
	const strategies = new Map([["creation", selectableCreation], ["membership", membershipChange], ["state", stateChange]]);
	return map(plans, plan => {
		const run = strategies.get(plan.strategy)(plan, conversions);
		const shape = decode(plan.input);
		return { company: true, versioned: true, selectable: !!plan.target,
			valid: input => !errors(input, shape).length && (!plan.member || input[plan.member] !== input[plan.target]),
			async prepare(input, keys, read, digest) {
				if (plan.target && input) keys = { ...keys, [plan.target]: input[plan.target] };
				if (plan.target && !keys[plan.target]) return { [directory.result]: await choices(keys, read) };
				return run(input, keys, read, digest);
			} };
	});
}

export function selectableCreation(plan, conversions) {
	const command = creationCommand(plan, conversions), initial = bindStage(plan.initial);
	const choices = map(plan.choices, choiceList);
	return async (input, keys, read) => {
		const before = {};
		await initial(before, keys, transitionReads(plan, read));
		if (input) return command.prepare(input, keys, read);
		const display = { ...plan.options, ...project(before, plan.display) };
		for (const [key, list] of Object.entries(choices)) display[key] = await list(keys, read);
		return display;
	};
}

/** Compare the complete remaining membership set, independent of presentation order. */
export function membershipChange(plan) {
	const initial = bindStage(plan.initial), entry = predicate(plan.entry), replyShape = decode(plan.reply);
	const selected = choiceList(plan.selected), available = choiceList(plan.available), assigned = choiceList(plan.assigned);
	const identity = row => stageValue(row, plan.identity);
	return async (input, keys, read) => {
		if (!(await selected(keys, read)).some(item => item.id === keys[plan.target])) return { blocked: true };
		const load = async () => {
			const snapshot = {};
			await initial(snapshot, keys, transitionReads(plan, read));
			const rows = stageValue(snapshot.view, plan.assigned.rows);
			if (!rows.every(item => entry({ keys, item }))) throw Error("Invalid membership");
			return snapshot.view;
		};
		const view = await load(), choices = await assigned(keys, read, view);
		if (!input) return { assigned: choices, available: await available(keys, read) };
		const member = input[plan.member], adding = input[plan.toggle];
		const match = row => stageValue(row, plan.foreign) === member;
		const peers = page => stageValue(page, plan.assigned.rows).filter(row => !match(row)).sort((a, b) => identity(a) - identity(b));
		const existing = stageValue(view, plan.assigned.rows).find(match);
		if ((existing ? identity(existing) : null) !== input.was) return { result: "conflict" };
		if (!!existing === adding) return { result: "unchanged" };
		if (!(adding ? await available(keys, read) : choices).some(item => item.id === member)) return { blocked: true };
		const request = writeRequest(plan.requests[adding ? "add" : "remove"], { ...keys, [plan.member]: member });
		return { request, identity: adding, async reconcile(status, reply) {
			if (status < 200 || status >= 300 || adding && errors(reply, replyShape).length) return { result: "unconfirmed" };
			try {
				const after = await load(), saved = stageValue(after, plan.assigned.rows).find(match);
				const exact = adding ? saved && identity(saved) === reply &&
					(await assigned(keys, read, after)).some(item => item.id === member) : !saved;
				if (exact && jsonEqual(peers(view), peers(after))) return { result: "applied" };
			} catch { /* Never retry an ambiguous membership change. */ }
			return { result: "unconfirmed" };
		} };
	};
}

/** Select one declared transition from a freshly checked snapshot. */
export function stateChange(plan) {
	const initial = bindStage(plan.initial), guard = predicate(plan.guard), patch = documentUpdate(plan.patch);
	// Initialise replacement containers before assigning sibling leaves, regardless of JSON key order.
	const fields = [...new Set([...plan.patch.replace, ...Object.keys(plan.current)])];
	const allowed = map(plan.allowed, predicate), operations = map(plan.operations, bindOperation);
	const states = map(plan.states, state => {
		const matches = predicate(state.check);
		return row => matches(row) && (state.empty ?? []).every(path => stageValue(row, path) == null) &&
			Object.entries(state.equal ?? {}).every(([a, b]) => jsonEqual(stageValue(row, a), stageValue(row, b)));
	});
	return async (input, keys, read, digest) => {
		const load = async () => {
			const snapshot = {};
			await initial(snapshot, keys, transitionReads(plan, read));
			return map(project(snapshot, plan.snapshot), value => value ?? null);
		};
		const raw = await load(), before = patch.comparable(raw), was = await digest(raw);
		const context = { ...before, keys, ...project(before, plan.current) };
		const modes = Object.keys(states).filter(name => states[name](context));
		if (modes.length !== 1) return { blocked: true };
		const [mode] = modes, exposed = Object.fromEntries(plan.expose.map(key => [key, context[key]]));
		const options = Object.keys(allowed).filter(name => allowed[name]({ ...context, mode }));
		if (!input) return { was, mode, modes: options, ...exposed, ...plan.options };
		if (input.was !== was) return { result: "conflict" };
		if (!options.includes(input.mode)) return { blocked: true };
		if (mode === input.mode && plan.expose.every(key => input[key] === exposed[key])) return { result: "unchanged" };
		if (!guard(context)) return { blocked: true };
		const op = plan.operations[input.mode];
		const args = { ...keys, ...structuredClone(argumentsFrom(raw, { copy: plan.copy, omit: op.omit })), ...project(before, op.bind),
			...map(plan.pluck, ([path, field]) => stageValue(raw, path).map(item => stageValue(item, field))) };
		const edits = Object.fromEntries(fields.map(key => [key, plan.expose.includes(key) ? input[key] : context[key]]));
		Object.assign(args, edits);
		patch.apply(args, edits);
		const change = operations[input.mode](before, args, null, async () => patch.comparable(await load()));
		return { request: change.request, async reconcile(status) {
			if (status >= 400 && status < 500) return { result: status === 409 ? "conflict" : "rejected" };
			return { result: await change.confirm().catch(() => null) ? "applied" : "unconfirmed" };
		} };
	};
}

// EOF
