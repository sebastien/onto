/** Module: admission — bind read contracts before source observations are produced. */
import { requestFor, ViewReadError } from "./requests.js";
import { predicate } from "./selection.js";
import { stageValue } from "./transitions.js";
import { compareCodePoints } from "./values.js";

function array(value, path) {
	const items = path ? stageValue(value, path) : value;
	if (!Array.isArray(items)) throw Error(`Expected a collection at ${path}`);
	return items;
}

/** Whether a source value is evidence of a population: empty text, lists and records are not, as in Python. */
function present(value) {
	return value && typeof value === "object" ? Object.keys(value).length > 0 : Boolean(value);
}

function fields(spec) {
	const checks = Object.entries(spec ?? {}).map(([path, shape]) => [path, predicate(shape)]);
	return row => checks.every(([path, accept]) => accept(stageValue(row, path)));
}

function match(spec) {
	const entries = Object.entries(spec ?? {});
	return (row, key) => entries.every(([path, expected]) => {
		const value = stageValue(row, path);
		if (expected !== "$input") return value === expected;
		if (!Number.isInteger(value) || value <= 0) throw Error(`Invalid reference at ${path}`);
		return value === key;
	});
}

/** Replace a projected branch without mutating the supplied recording. */
function replace(row, path, value) {
	if (!path) return value;
	const [name, ...rest] = path.split(".");
	return { ...row, [name]: rest.length ? replace(row[name], rest.join("."), value) : value };
}

function bindNode(spec, identity, conversions) {
	const valid = fields(spec.fields), admit = fields(spec.admit), retained = fields(spec.retained);
	const same = Object.entries(spec.same ?? {});
	const cases = new Map(Object.entries(spec.cases ?? {}).map(([key, rule]) => [key, bindNode(rule, identity, conversions)]));
	const children = (spec.collections ?? []).map(rule => bindCollection(rule, identity, conversions));
	const derive = Object.entries(spec.derive ?? {}).map(([target, [name, path]]) => [target, conversions[name], path]);
	const keep = match(spec.keep), related = Object.entries(spec.keepWith ?? {}).map(([path, test]) => [path, match(test)]);
	return (row, parent, context) => {
		const { key } = context;
		if (spec.discriminator) {
			const name = stageValue(row, spec.discriminator);
			if (typeof name !== "string") throw Error(`Invalid discriminator at ${spec.discriminator}`);
			const kind = name.split(".").at(-1);
			if (!cases.has(kind)) throw Error(`${spec.unknown} ${kind}`);
			return cases.get(kind)(row, parent, context);
		}
		for (const path of spec.ids ?? []) {
			if (stageValue(row, path) !== key) throw Error(`${path.split(".").at(-1)} does not match the requested record`);
		}
		if (!admit(row)) throw new ViewReadError("Record outside the requested population", "OutsideView");
		for (const [path, other] of same) {
			const expected = other.startsWith("$parent.") ? stageValue(parent, other.slice(8)) : stageValue(row, other);
			if (!identity(expected) || stageValue(row, path) !== expected)
				throw Error(`${path.split(".").at(-1)} does not match the requested record`);
		}
		if (!valid(row)) throw Error(`Invalid fields at ${spec.path ?? "root"}`);
		for (const child of children) row = child(row, context);
		if (!keep(row, key) || related.some(([path, test]) => !array(row, path).some(item => test(item, key)))) return undefined;
		if (!retained(row)) throw Error(`Invalid retained row at ${spec.path}`);
		for (const [path, convert, source] of derive) row = replace(row, path, convert(stageValue(row, source)));
		for (const [path, value] of Object.entries(spec.assign ?? {})) row = replace(row, path, value === "$input" ? key : value);
		return row;
	};
}

function bindCollection(rule, identity, conversions) {
	const select = bindNode(rule, identity, conversions), contains = match(rule.contains), require = match(rule.require);
	const absent = match(rule.absentIf);
	return (parent, context) => {
		const rows = array(parent, rule.path);
		const result = rows.map(row => select(row, parent, context)).filter(row => row !== undefined);
		if (rule.contains && !rows.some(row => contains(row, context.key)) ||
			rule.require && !result.some(row => require(row, context.key)))
			throw Error(rule.message ?? `Missing required member at ${rule.path}`);
		if (!result.length || rule.absentIf && result.every(row => absent(row, context.key))) {
			context.emptyTypes.push(...rule.empty ?? []);
			if (rule.emptyInput) context.emptyInputs.push(rule.emptyInput);
		}
		return replace(parent, rule.target ?? rule.path, result);
	};
}

/** Correlate optional rows with a unique owner and the same linked identity. */
function checkSubset(doc, { rows, of, key, value }, identity) {
	if (stageValue(doc, rows) === undefined) return;
	const owners = new Map();
	for (const row of array(doc, of)) {
		const id = stageValue(row, key), linked = stageValue(row, value);
		if (!identity(id) || !identity(linked) || owners.has(id)) throw Error(`Invalid or ambiguous owner in ${of}`);
		owners.set(id, linked);
	}
	for (const row of array(doc, rows)) {
		const id = stageValue(row, key);
		if (!owners.has(id) || owners.get(id) !== stageValue(row, value)) throw Error(`Unmatched or repeated member in ${rows}`);
		owners.delete(id);
	}
}

function bindRead({ contract }, identity, conversions) {
	const select = bindNode(contract, identity, conversions);
	const populations = Object.entries(contract.populations ?? {}).map(([type, rules]) => [type,
		Object.entries(rules).map(([path, rule]) => [path, typeof rule !== "string" ? fields(rule) :
			rule.endsWith(".length") ? row => array(row, rule.slice(0, -7)).length : row => !rule || present(stageValue(row, rule))])]);
	return (key, data) => {
		if (identity && !identity(key)) throw Error("Invalid read identity");
		const { count, subset } = contract;
		if (count) {
			const size = array(data, "rows").length, total = data.count;
			if (count === "complete" && (!Number.isInteger(total) || total > size))
				throw new ViewReadError(`${total} listed, ${size} returned`, "IncompleteList");
			if (count === "single" && (total !== size || size > 1) || count === "page" && (!Number.isInteger(total) || total < size))
				throw Error(`Invalid list count ${total} for ${size} rows`);
			if (count === "single" && !size) throw new ViewReadError("Missing requested record", "OutsideView");
		}
		if (subset) checkSubset(data, subset, identity);
		const context = { key, emptyTypes: [], emptyInputs: [] };
		const document = select(data, null, context);
		for (const [type, rules] of populations)
			if (!rules.some(([path, test]) => array(document, path).some(test))) context.emptyTypes.push(type);
		return { document, emptyTypes: context.emptyTypes, emptyInputs: context.emptyInputs };
	};
}

/** Refuse source records whose discriminator the mapping cannot safely select; a missing one reads as null. */
function bindScope(rules) {
	const guards = rules.map(rule => ({ ...rule, accept: predicate(rule.accept) }));
	return ({ instances, claims }) => {
		for (const { type, member, accept, message } of guards) {
			const values = new Map(claims.filter(claim => claim.p === member).map(claim => [claim.s, claim.v]));
			for (const handle of Object.keys(instances).filter(key => instances[key].type === type).sort(compareCodePoints)) {
				const value = values.get(handle) ?? null;
				if (accept(value)) continue;
				const text = value === null ? "None" : typeof value === "string" ? `'${value}'` : JSON.stringify(value);
				throw Error(`${handle}: ${message.replaceAll("{value}", () => text)}`);
			}
		}
	};
}

/** Bind trusted response checks and required mapping discriminators once per catalogue. */
export function admission({ reads, lists, scope, identity }, conversions) {
	const id = predicate(identity);
	const plans = new Map([...Object.entries(reads).map(([name, spec]) => [name, bindRead(spec, id, conversions)]),
		...Object.entries(lists).map(([name, spec]) => [name, bindRead(spec, null, conversions)])]);
	return {
		check(name, key, data) {
			if (!plans.has(name)) throw Error(`Unknown read ${name}`);
			return plans.get(name)(key, data);
		},
		validate: bindScope(scope),
	};
}

/** Complete bounded pages or expand abbreviated members using a trusted detail read. */
export function followPages(send, { catalogue, reads }) {
	const identity = predicate(catalogue.identity);
	const rules = new Map(Object.entries(catalogue.follow));
	return async (item, ...rest) => {
		const response = await send(item, ...rest);
		const rule = rules.get(item.path);
		if (!rule || response?.status !== 200) return response;
		const doc = response.data;
		if (rule.detail) {
			const data = [];
			for (const row of array(doc, "")) {
				const members = array(row, rule.rows);
				if (!members.length || Array.isArray(members[0])) {
					data.push(row);
					continue;
				}
				const id = stageValue(row, rule.key);
				if (!identity(id) || stageValue(row, rule.mirror) !== id ||
					!members.some(member => stageValue(member, rule.member) === item.body)) throw Error(rule.message);
				const detail = await send(requestFor(reads[rule.detail], id), ...rest);
				if (detail.status !== 200) return detail;
				if (stageValue(detail.data, rule.key) !== id) throw Error("Mismatched detail identity");
				data.push(detail.data);
			}
			return { ...response, data };
		}
		if (!item.body || !Object.hasOwn(item.body, rule.when)) return response;
		const rows = [...array(doc, "rows")], key = row => stageValue(row, rule.key), seen = new Set(rows.map(key));
		for (let page = item.body[rule.page] + 1; Number.isInteger(doc.count) && rows.length < doc.count && page < rule.limit; page++) {
			const more = await send({ ...item, body: { ...item.body, [rule.page]: page } }, ...rest);
			if (more?.status !== 200) return more;
			const size = rows.length;
			for (const row of array(more.data, "rows")) {
				if (seen.has(key(row))) continue;
				rows.push(row);
				seen.add(key(row));
			}
			if (size === rows.length) break;
		}
		return { ...response, data: { ...doc, rows } };
	};
}

// EOF
