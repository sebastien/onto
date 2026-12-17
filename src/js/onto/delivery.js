/** Module: delivery — bind local reads, closed response projections and record-owned resources. */
import { decode, errors } from "hexa/shapes.js";
import { listRequestFor, writeRequest } from "./requests.js";
import { stageValue } from "./transitions.js";

const positive = value => Number.isSafeInteger(value) && value > 0;
// A capture stays encoded, so a dot segment can also hide between encoded separators.
const TRAVERSAL = /(?:^|%2f|%5c)(?:\.|%2e){1,2}(?:$|%2f|%5c)/i;
const identifier = text => /^[1-9]\d{0,15}$/.test(text) && positive(Number(text));

/** Select a reviewed transport target without re-encoding an already encoded capture. */
export function externalRoutes({ prefix, routes }) {
	const positions = new Set();
	for (const key of Object.keys(routes)) {
		const index = key.split("/").indexOf("{}");
		if (index > 0) positions.add(index);
	}
	return (method, path, mode = "hosted") => {
		if (!["hosted", "local", "default"].includes(mode) || !path.startsWith("/") || /[?#\\\s{}]/.test(path)) return;
		const key = `${method} ${path}`;
		let route = routes[key], value;
		if (!route) {
			const parts = key.split("/");
			for (const index of positions) {
				value = parts[index];
				if (!value || TRAVERSAL.test(value)) continue;
				parts[index] = "{}";
				route = routes[parts.join("/")];
				parts[index] = value;
				if (route) break;
			}
		}
		if (!route || route.local && mode !== "local") return;
		if (mode === "default" && route.default !== true &&
			!(route.default === "positive" && /^[1-9]\d{0,15}$/.test(value))) return;
		return prefix + route.target.replace("{}", () => value);
	};
}

/** Bind only the declared response leaves, including nullable display fields. */
export function projectFields(fields, row) {
	function extract(rule) {
		if (typeof rule === "string") return stageValue(row, rule);
		if (rule.join) return rule.join.map(text => extract({ text })).filter(Boolean).join(rule.separator);
		if (rule.any) return rule.any.some(extract);
		if (rule.text || rule.boolean) {
			const value = stageValue(row, rule.text ?? rule.boolean);
			return typeof value === (rule.text ? "string" : "boolean") ? value : null;
		}
		const nested = projectFields(rule.optional ?? rule, row);
		return rule.optional && !Object.values(nested).some(Boolean) ? null : nested;
	}
	return Object.fromEntries(Object.entries(fields).map(([key, rule]) => [key, extract(rule)]));
}

/** Resolve dated facts only from a declared root or an exact section provenance template. */
export function* datedFacts(plan, facts, access) {
	for (const fact of facts) {
		if (!["string", "number", "boolean"].includes(typeof fact.value)) continue;
		const assessment = fact.field === `${plan.population}.${plan.member}` ||
			(fact.population === plan.population && fact.member === plan.member);
		let id;
		if (assessment) id = Number(access.rootValue(plan.root, fact.subject));
		else if (typeof fact.source === "string") {
			const source = fact.source.slice(fact.source.lastIndexOf(plan.separator) + plan.separator.length);
			for (const [prefix, suffix] of plan.sources) {
				if (!source.startsWith(prefix) || !source.endsWith(suffix)) continue;
				const capture = source.slice(prefix.length, source.length - suffix.length);
				if (identifier(capture)) id = Number(capture);
			}
		}
		if (!positive(id)) continue;
		const time = assessment ? fact.value : fact[plan.date];
		yield { fact, id, date: typeof time === "string" ? time.slice(0, 10) : "" };
	}
}

/** Project each admitted fact once per group, numbering subjects in display order. */
export function groupedFacts(plan, facts, access, { from, to }) {
	const { grouping } = plan, project = sourceProjection(grouping);
	const groups = new Map(), subjects = new Map();
	let undated = false;
	for (const event of datedFacts(plan, facts, access)) {
		if (!event.date && (from || to)) { undated = true; continue; }
		if (from && event.date < from || to && event.date > to) continue;
		const fields = projectFields(grouping.fields, event), key = JSON.stringify(fields);
		if (!groups.has(key)) groups.set(key, { fields, lines: new Set() });
		const subject = stageValue(event, grouping.subject);
		if (!subjects.has(subject)) subjects.set(subject, subjects.size + 1);
		for (const line of project("line", { ...event, ordinal: subjects.get(subject) }))
			groups.get(key).lines.add(line);
	}
	return { undated, sources: Array.from(groups.values(), ({ fields, lines }) =>
		({ ...fields, kind: plan.kind, text: [...lines].join(grouping.separator) })) };
}

/** Construct the local URL from a shared route declaration. */
export function localRead(route, args = {}) {
	const { path } = writeRequest({ path: route.path }, args);
	return route.query ? `${path}?${new URLSearchParams(route.query.map(key => [key, args[key]]))}` : path;
}

/** Match a local read before credentials are obtained. Invalid query parameters are distinct from unknown paths. */
export function deliveryReads(plans) {
	const entries = Object.values(plans).map(plan => {
		const parameters = Object.entries(plan.parameters ?? {});
		if (JSON.stringify(parameters.map(([key]) => key)) !== JSON.stringify(plan.route.query ?? []))
			throw Error("Unbound read parameters");
		return { plan, parameters, shape: decode(plan.shape),
			patterns: Object.entries(plan.patterns ?? {}).map(([key, source]) => [key, new RegExp(source)]) };
	});
	return url => {
		for (const { plan, shape, parameters, patterns } of entries) {
			const { route, request } = plan, args = {};
			if (route.key) {
				const id = url.pathname.split("/").at(-1);
				if (!identifier(id)) continue;
				args[route.key] = Number(id);
			}
			if (url.pathname !== writeRequest({ path: route.path }, args).path) continue;
			if (route.query) {
				const keys = [...url.searchParams.keys()];
				if (keys.some(key => !route.query.includes(key)) || new Set(keys).size !== keys.length) return null;
				for (const [key, spec] of parameters) {
					const raw = url.searchParams.get(key) ?? spec.default ?? "";
					if (spec.min !== undefined) {
						const value = Number(raw);
						if (!Number.isSafeInteger(value) || value < spec.min || value > spec.max) return null;
						args[key] = value + spec.offset;
					} else {
						const value = spec.trim ? raw.trim() : raw;
						if (value.length > spec.maxLength) return null;
						if (value || !spec.omitEmpty) args[key] = value;
					}
				}
			} else if (url.search) continue;
			function valid(row) {
				const key = stageValue(row, plan.key);
				return positive(key) && !errors(row, shape).length &&
					(!plan.identity || stageValue(row, plan.identity) === key) &&
					(!plan.match || args[plan.match] === key) &&
					patterns.every(([path, pattern]) => pattern.test(stageValue(row, path)));
			}
			const project = row => projectFields(plan.fields, row);
			const bound = route.query ? listRequestFor(plan, args) : writeRequest(request, args);
			return { request: bound, session: !!plan.summary?.session, project(view, session) {
				if (!plan.collection) return valid(view) ? project(view) : null;
				const { items, total, output, limit, minimum } = plan.collection;
				const rows = stageValue(view, items), count = stageValue(view, total);
				if (!Array.isArray(rows) || rows.length > limit || !Number.isSafeInteger(count) ||
					count < (minimum === "length" ? rows.length : minimum) || !rows.every(valid)) return null;
				const summary = { session, count, limit, mismatch: count !== rows.length,
					capped: plan.capped && stageValue(view, plan.capped) === true };
				return { ...projectFields(plan.summary, summary), [output]: rows.map(project) };
			} };
		}
	};
}

/** Match filing links against named request values, never against browser-provided predicates. */
export function filedBy(rule, row, args) {
	const expected = writeRequest({ path: "/", body: rule }, args).body;
	return Object.entries(expected).every(([path, value]) => stageValue(row, path) === value);
}

/** Stream each complete, bounded page and refuse duplicate identities or stalled coverage. */
export async function* sourcePages(plan, args, read) {
	const seen = new Set();
	let total;
	for (let page = plan.first; page < plan.first + plan.limit; page++) {
		const batch = await read(writeRequest(plan.request, { ...args, page }));
		const rows = stageValue(batch, plan.items), count = stageValue(batch, plan.total);
		total ??= count;
		if (!Number.isSafeInteger(count) || count !== total || !Array.isArray(rows) ||
			rows.length > plan.request.body.pageSize || seen.size + rows.length > count)
			throw Error("Invalid source coverage");
		for (const row of rows) {
			const id = stageValue(row, plan.key);
			if (!positive(id) || seen.has(id)) throw Error("Invalid source identity");
			seen.add(id);
			yield row;
		}
		if (seen.size === count) return;
		if (!rows.length) break;
	}
	throw Error("Incomplete source coverage");
}

/** A direct or encoded-evidence request built from a trusted resource declaration. */
export function downloadPath(plan, args) {
	if (plan.evidence) args = { ...args, evidence: JSON.stringify(writeRequest({ path: "/", body: plan.evidence }, args).body) };
	return writeRequest({ path: plan.path }, args).path;
}

/** Bind ordered, nested projections to their parent records and trusted filing arguments. */
export function sourceProjection(plan, conversions) {
	function bind(step) {
		const check = step.check && decode({ $loose: step.check });
		const children = (step.steps ?? []).map(bind);
		const variables = Object.entries(step.bind ?? {});
		const nested = new Map();
		for (const rule of Object.values(step.emit ?? {})) if (rule?.each) nested.set(rule, bind(rule));
		return (parent, args, output) => {
			const rows = step.each ? stageValue(parent, step.each) ?? (step.required ? null : []) : [parent];
			if (!Array.isArray(rows)) throw Error("Invalid source collection");
			for (const row of rows) {
				const scope = step.each ? { ...parent, [step.as]: row } : { ...parent };
				const get = path => stageValue(scope, path);
				const keys = paths => ({ ...args, ...projectFields(paths, scope) });
				if (check && errors(scope, check).length || step.positive && !positive(get(step.positive))) continue;
				if (step.nonblank && !get(step.nonblank)?.trim()) continue;
				if (step.unlessEmitted && output.length && !step.unlessEmitted.some(path => {
					const value = get(path);
					return Array.isArray(value) ? value.length : value;
				})) continue;
				if (step.link) {
					const { rule, from, args: paths } = step.link;
					const links = get(from), values = keys(paths);
					if (Array.isArray(links) !== Boolean(step.link.many)) continue;
					if (!(step.link.many ? links : [links]).some(link => filedBy(plan.filing[rule], link, values))) continue;
				}
				function extract(rule) {
					if (typeof rule === "string") return get(rule);
					if (Object.hasOwn(rule, "literal")) return rule.literal;
					if (rule.convert) return conversions[rule.convert](get(rule.from));
					if (rule.download) return downloadPath(plan.downloads[rule.download], keys(rule.args));
					if (rule.if) return get(rule.if) ? rule.yes : rule.no;
					if (rule.lookup) {
						const table = plan[rule.lookup], key = get(rule.from);
						return Object.hasOwn(table, key) ? table[key] : plan[rule.fallback];
					}
					if (rule.missing) return !output.length && plan[rule.missing].includes(get(rule.from));
					if (rule.format) {
						if (rule.require && !get(rule.require)) return null;
						const text = rule.format.replace(/\{([\w.]+)\}/g, (_, path) => get(path) ?? "");
						return rule.trim ? text.trim() : text;
					}
					if (rule.first) {
						const first = item => rule.first.map(path => stageValue(item, path)).map(value => rule.trim ? value?.trim() : value).find(Boolean);
						if (!rule.join) return first(scope);
						const list = get(rule.join);
						return (Array.isArray(list) ? list : [list]).map(first).filter(Boolean).join(rule.separator);
					}
					if (rule.each) {
						const items = [];
						nested.get(rule)(scope, args, items);
						return items;
					}
					throw Error("Unknown source expression");
				}
				for (const [name, rule] of variables) scope[name] = extract(rule);
				if (step.emit) output.push(typeof step.emit === "string" || step.emit.format ? extract(step.emit)
					: Object.fromEntries(Object.entries(step.emit).map(([key, rule]) => [key, extract(rule)])));
				for (const child of children) child(scope, args, output);
			}
		};
	}
	const sources = new Map(Object.entries(plan.projections).map(([name, steps]) => [name, steps.map(bind)]));
	return (name, root, args) => {
		const output = [];
		for (const run of sources.get(name)) run({ root }, args, output);
		return output;
	};
}

function resourceKeys(spec, kind, key) {
	if (!Object.hasOwn(spec.keys, kind)) return;
	const keys = spec.keys[kind], values = String(key).split("-");
	if (values.length !== keys.length || !values.every(identifier)) return;
	return Object.fromEntries(keys.map((name, i) => [name, Number(values[i])]));
}

/** Use the same key grammar for links and Worker dispatch. */
export function resourceLinks(spec) {
	return (kind, key) => resourceKeys(spec, kind, key)
		? { href: `${spec.path}${kind}/${key}`, preview: `${spec.preview}${kind}/${key}` }
		: { href: null, preview: null };
}

/** Resolve direct, compound-evidence or identity-checked indirect resource paths. */
export function resourceRead(spec, kind, key) {
	const args = resourceKeys(spec, kind, key);
	if (!args) return;
	const plan = spec.plans[kind];
	return { filed: !!plan.evidence, lookup: plan.lookup && writeRequest({ path: plan.lookup }, args).path,
		path(view) {
			if (plan.lookup) {
				const file = stageValue(view, plan.source);
				if (!positive(file) || stageValue(view, plan.identity) !== args[plan.match]) return;
				return writeRequest({ path: plan.path }, { [plan.target]: file }).path;
			}
			return downloadPath(plan, args);
		} };
}

// EOF
