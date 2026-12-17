/** Module: scoped-list — qualify a list, change one entry and verify its effect and preserved siblings. */
import { decode, errors, slot } from "hexa/shapes.js";
import { responseValue, writeRequest } from "./requests.js";
import { bindStage, transitionReads } from "./transitions.js";
import { jsonEqual } from "./values.js";
import { documentUpdate } from "./writing.js";

/** One update supplies the display. Reject overlapping input shapes rather than choosing by registration order. */
export function scopedActions(plans, idShape, conversions) {
	const actions = Object.values(plans).map(plan => scopedList(plan, idShape, conversions));
	const updates = actions.filter(action => action.effect === "update");
	if (updates.length !== 1) throw Error("Expected one list display");
	function select(input) {
		const matches = actions.filter(action => action.valid(input));
		return matches.length === 1 ? matches[0] : null;
	}
	return { versioned: true, company: false, select, display: updates[0].display,
		valid: input => !!select(input),
		prepare(input, keys, read) {
			if (input === null) return updates[0].display(keys, read);
			const action = select(input);
			return action ? action.prepare(input, keys, read) : { invalid: true };
		} };
}

/** Bind a trusted list operation once. Route keys and the principal come from the host. */
export function scopedList(plan, idShape, conversions) {
	for (const [name, entry] of Object.entries(plan.slots)) slot(name, decode(entry.shape));
	const checks = Object.fromEntries(Object.entries(plan.checks).map(([key, shape]) => [key, decode(shape)]));
	const matches = (name, value) => !errors(value, checks[name]).length;
	const shape = decode(plan.shape), inputShape = decode(plan.input), identity = decode(idShape);
	const parent = plan.parent && bindStage(plan.parent), writer = plan.writer && documentUpdate(plan.writer);
	const creating = plan.effect === "create", removing = plan.effect === "remove";
	const { scope, singleton, clock } = plan;
	const keyOf = row => responseValue(row, plan.key);
	const project = row => Object.fromEntries(Object.entries(plan.fields).map(([key, path]) => [key, responseValue(row, path) ?? null]));
	const resultRow = row => plan.resultRow && row ? { [plan.resultRow]: project(row) } : {};
	const valid = input => !errors(input, inputShape).length;
	const scoped = (row, keys) => !scope || row[scope.list].some(link => matches("scope", { keys, link }));

	async function snapshot(readJson, keys, display = false) {
		const data = await readJson(writeRequest(plan.read, keys));
		if (errors(data, shape).length || checks.snapshot && !matches("snapshot", { data, keys }))
			throw Error("Incomplete list response");
		const rows = data[plan.rows];
		if (new Set(rows.map(keyOf)).size !== rows.length) throw Error("Duplicate list identity");
		if (singleton && !matches("eligible", { row: rows[0], keys })) throw Error("Ineligible list entry");
		if (plan.rowsOnly && !rows.every(row => matches("eligible", { row, keys }))) throw Error("Ineligible list entry");
		if (display && !singleton) return plan.rowsOnly ? rows : rows.filter(row => scoped(row, keys) && matches("visible", { row, keys }));
		for (const row of rows) {
			if (!scoped(row, keys)) throw Error("Entry outside the requested scope");
			if (scope) {
				const order = link => JSON.stringify(scope.sort.map(key => link[key]));
				row[scope.list].sort((a, b) => order(a).localeCompare(order(b)));
			}
		}
		rows.sort((a, b) => keyOf(a) - keyOf(b));
		return { data, rows, selected: rows.find(row => keyOf(row) === keys[plan.identity]) };
	}

	function added(row, keys) {
		if (!row || !matches("eligible", { row, keys }) || checks.added && !matches("added", { row, keys })) return false;
		if (plan.timestamp && !Number.isFinite(Date.parse(responseValue(row, plan.timestamp)))) return false;
		return Object.entries(plan.added).every(([key, path]) => {
			const value = responseValue(row, path), normalize = plan.normalize?.[key];
			return (normalize ? conversions[normalize](value) : value) === keys[key];
		});
	}

	function unchangedPeers(snapshot, id) {
		const peers = snapshot.rows.filter(row => keyOf(row) !== id);
		return plan.rowsOnly ? peers : { ...snapshot.data, [plan.rows]: peers };
	}

	return {
		valid, effect: plan.effect,
		async display(keys, readJson, allow = false) {
			const view = await snapshot(readJson, keys, true);
			if (plan.rowsOnly) return view.map(project);
			return singleton ? project(view.selected) : view.map(row => ({
				...project(row), [plan.flag]: allow && matches("eligible", { row, keys }),
			}));
		},
		async prepare(input, context, readJson) {
			if (!valid(input)) return { invalid: true };
			const keys = { ...context, ...plan.constants };
			for (const [name, path] of Object.entries(plan.arguments)) {
				const value = responseValue(input, path), convert = plan.convert?.[name];
				keys[name] = convert ? conversions[convert](value) : value;
			}
			if (parent) await parent({}, keys, transitionReads(plan, readJson));
			const before = creating && singleton ? null : await snapshot(readJson, keys);
			const row = before?.selected;
			let expected;
			if (!creating) {
				if (!row) {
					if (plan.rowsOnly) return { result: "conflict" };
					if (removing) return { stale: true };
					throw Error("Missing scoped entry");
				}
				if (!removing && checks.author && !matches("author", { keys, row })) return { result: "rejected", status: 403 };
				const current = project(row);
				if (Object.entries(plan.observed).some(([key, path]) => current[key] !== responseValue(input, path)) ||
					!removing && checks.visible && !matches("visible", { keys, row }))
					return removing && !plan.absent ? { stale: true } : { result: "conflict", ...resultRow(row) };
				if (removing && !matches("eligible", { keys, row })) return { forbidden: true };
			}
			if (writer) {
				expected = structuredClone(row);
				const edits = Object.fromEntries(Object.keys(plan.writer.paths).filter(key => Object.hasOwn(keys, key)).map(key => [key, keys[key]]));
				writer.apply(expected, edits);
				if (jsonEqual(row, expected)) return { result: "unchanged", ...resultRow(row) };
			}
			const request = writeRequest(plan.request, keys), started = Date.now();
			return { request, identity: creating, async reconcile(status, reply) {
				if (status === 409 && plan.effect === "update" && !plan.unverified) return { result: "conflict" };
				if (status >= 400 && status < 500) return { result: "rejected", ...(!plan.unverified && { status }) };
				if (creating) {
					if (errors(reply, identity).length) return { result: plan.unknown ?? "unconfirmed" };
					keys[plan.identity] = reply;
				}
				const id = keys[plan.identity], resultId = { [plan.identity]: id };
				const failed = plan.unverified ?? (creating || status >= 200 && status < 300 ? "unconfirmed" : "uncertain");
				try {
					const after = await snapshot(readJson, keys), saved = after.selected;
					if (!singleton && (!jsonEqual(unchangedPeers(before, id), unchangedPeers(after, id)) ||
						creating && before.rows.some(item => keyOf(item) === id))) return { result: failed, ...(plan.returnUnconfirmedId && resultId) };
					if (clock && keys[clock.when] === clock.value) {
						const stamp = project(saved)[clock.field], time = Date.parse(stamp);
						if (stamp === project(row)[clock.field] || !(time >= started - clock.skew && time <= Date.now() + clock.skew))
							return { result: failed, ...resultRow(saved) };
						writer.apply(expected, { [clock.field]: stamp });
					}
					const exact = creating ? added(saved, keys) : plan.absent ? !saved : saved ? jsonEqual(expected, saved) : removing;
					return { result: exact ? "applied" : failed, ...resultRow(saved),
						...(plan.resultId && (exact || plan.returnUnconfirmedId) && resultId) };
				} catch {
					return { result: plan.unverified ?? (creating ? "unconfirmed" : "uncertain"),
						...(plan.returnUnconfirmedId && resultId) };
				}
			} };
		},
	};
}

// EOF
