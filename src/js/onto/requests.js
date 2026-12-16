/**
 * Module: requests — fill a view read's request template into a hexa `RequestSend` request, as `integrations/hexa/requests.py`.
 *
 * A read's `request` is `{method?, path, api?, query?, headers?, body?}`. In `path`, `{name}` (the input's name)
 * is the input value as one encoded path segment; elsewhere a string `"{name}"` is the value itself, and `{name}`
 * within a longer string its text. A read's `source` spells the response's provenance token the same way.
 * Only path substitutions are encoded here; the host sending the request must handle its other fields safely.
 */

import { p } from "hexa/runtime.js";

// -----------------------------------------------------------------------------
//
// DEFINITIONS
//
// -----------------------------------------------------------------------------

export const REQUEST_KEYS = ["method", "path", "api", "query", "headers", "body"];
const RE_PLACEHOLDER = /\{([A-Za-z_][A-Za-z0-9_]*)\}/g;
const ABSENT = Symbol("absent");

/** A read failure the host attributes to the source; its `reason` is reported. */
export class ViewReadError extends Error {
	constructor(message, reason = "UnreadableResponse") {
		super(message);
		this.reason = reason;
	}
}

/** The value at a dotted path of a response, or undefined. */
export function responseValue(data, path) {
	for (const step of path.split(".")) data = data && typeof data === "object" && !Array.isArray(data) && Object.hasOwn(data, step) ? data[step] : undefined;
	return data;
}

function deleted(record, rule) {
	const flag = rule.deleted ? responseValue(record, rule.deleted) : null;
	if (!record || typeof record !== "object" || Array.isArray(record) || flag != null && typeof flag !== "boolean")
		throw new ViewReadError("Expected a record with an optional boolean deletion flag");
	return flag;
}

/** Run checks on a private copy, including for preparatory reads of source operations. */
export function checkedDocument(read, name, value, request, result, access) {
	const source = requestSource(read, request, value), checks = read.checks, host = typeof access?.check === "function";
	const data = checks || host ? structuredClone(result.data) : result.data;
	const emptyTypes = [], emptyInputs = [];
	if (checks && Object.keys(checks).length) {
		if (checks.id && responseValue(data, checks.id) !== value)
			throw new ViewReadError("Response id does not match the requested key", "IdentityMismatch");
		if (deleted(data, checks)) throw new ViewReadError("The requested record was deleted", "Deleted");
		for (const [path, rule] of Object.entries(checks.collections ?? {})) {
			const rows = responseValue(data, path);
			if (!Array.isArray(rows)) throw new ViewReadError(`Expected a collection at ${path}`);
			let kept = 0;
			for (const row of rows) if (!deleted(row, rule)) rows[kept++] = row;
			rows.length = kept;
			if (!kept) {
				emptyTypes.push(...(rule.emptyTypes ?? []));
				emptyInputs.push(...(rule.emptyInputs ?? []));
			}
		}
	}
	if (!host) return { document: data, source, emptyTypes, emptyInputs };
	const response = access.check(name, value, { request, status: result.status, data, source });
	return { document: response.document, source: response.source, emptyTypes: [...(response.emptyTypes ?? []), ...emptyTypes],
		emptyInputs: [...(response.emptyInputs ?? []), ...emptyInputs] };
}

// -----------------------------------------------------------------------------
//
// UTILITIES
//
// -----------------------------------------------------------------------------

/** A key value as text (`String`). */
const parameterText = value => String(value);

/** A request template part with the input value: `"{name}"` is the value, `{name}` in a longer string its text. */
function templateFill(item, name, value) {
	const token = `{${name}}`;
	if (typeof item === "string") return item === token ? value : item.split(token).join(parameterText(value));
	if (Array.isArray(item)) return item.map(entry => templateFill(entry, name, value));
	if (item && typeof item === "object") return Object.fromEntries(Object.entries(item).map(([key, entry]) => [key, templateFill(entry, name, value)]));
	return item;
}

/**
 * A list read's template part with its parameters' values (spec-09 "List reads"): `"{name}"` is the value, `{name}` in
 * a longer string its text; a part whose placeholders are all absent is left out (`ABSENT`), or null.
 */
function templateFillMany(item, values, absent, parameters) {
	if (typeof item === "string") {
		const names = [...item.matchAll(RE_PLACEHOLDER)].map(match => match[1]);
		if (names.length && !names.some(name => Object.hasOwn(values, name))) {
			if (names.length === 1 && item === `{${names[0]}}`) absent = parameters[names[0]]?.absent ?? absent;
			return absent === "null" ? null : ABSENT;
		}
		if (names.length === 1 && item === `{${names[0]}}`) return values[names[0]];
		return item.replace(RE_PLACEHOLDER, (match, name) => Object.hasOwn(values, name) ? parameterText(values[name]) : match);
	}
	if (Array.isArray(item)) {
		const kept = item.map(entry => templateFillMany(entry, values, absent, parameters)).filter(entry => entry !== ABSENT);
		return item.length && !kept.length ? ABSENT : kept;
	}
	if (item && typeof item === "object") {
		const kept = Object.entries(item).map(([key, entry]) => [key, templateFillMany(entry, values, absent, parameters)]).filter(([, entry]) => entry !== ABSENT);
		return Object.keys(item).length && !kept.length ? ABSENT : Object.fromEntries(kept);
	}
	return item;
}

// -----------------------------------------------------------------------------
//
// HIGH-LEVEL API
//
// -----------------------------------------------------------------------------

/** A read's request template in its canonical member order, the method spelled out. */
export function requestTemplate(read) {
	return { method: read.request.method ?? "GET", ...Object.fromEntries(REQUEST_KEYS.slice(1).filter(key => Object.hasOwn(read.request, key)).map(key => [key, read.request[key]])) };
}

/** A read's `RequestSend` request for `value`; hexa's `p` encodes each path substitution as a segment. */
export function requestFor(read, value, page) {
	const literals = read.request.path.split(`{${read.input.name}}`);
	const path = p(Object.assign([...literals], { raw: [...literals] }), ...literals.slice(1).map(() => value));
	return Object.fromEntries(Object.entries(requestTemplate(read)).map(([key, item]) =>
		[key, key === "path" ? path : ["method", "api"].includes(key) ? item :
			page ? templateFillMany(item, { [read.input.name]: value, ...page }, "null", {}) : templateFill(item, read.input.name, value)]));
}

/** A write template substitutes each value once. Inserted strings are never parsed as placeholders. */
export function writeRequest(template, values) {
	const keys = [...template.path.matchAll(RE_PLACEHOLDER)].map(match => match[1]);
	const literals = template.path.split(/\{[A-Za-z_][A-Za-z0-9_]*\}/g);
	const request = { ...template };
	for (const name of keys) if (!Object.hasOwn(values, name)) throw new Error("operation.unread: " + name);
	request.path = p(Object.assign([...literals], { raw: literals }), ...keys.map(name => values[name]));
	for (const part of ["query", "headers", "body"]) {
		if (!Object.hasOwn(template, part)) continue;
		for (const [, key] of JSON.stringify(template[part]).matchAll(RE_PLACEHOLDER))
			if (!Object.hasOwn(values, key)) throw new Error("operation.unread: " + key);
		request[part] = templateFillMany(template[part], values, "null", {});
	}
	return request;
}

/** A list read's `RequestSend` request for its parameters' values, leaving out what no value fills. */
export function listRequestFor(read, values) {
	const parameters = read.list?.parameters ?? {};
	values = Object.fromEntries(Object.entries(values).map(([name, value]) => {
		const spelling = parameters[name]?.spelling;
		return [name, spelling === undefined ? value : templateFill(spelling, "value", value)];
	}));
	const request = {};
	for (const [key, item] of Object.entries(requestTemplate(read))) {
		const filled = ["method", "path", "api"].includes(key) ? item : templateFillMany(item, values, read.list?.absent, parameters);
		if (filled !== ABSENT) request[key] = filled;
	}
	return request;
}

/** A response's provenance token: the read's `source` template, else the request's API and path. */
export function requestSource(read, request, value) {
	if (read.source !== undefined) return read.source.split(`{${read.input.name}}`).join(parameterText(value));
	return (request.api !== undefined ? request.api + ":" : "") + request.path;
}

// EOF
