/** Response contracts and the absence evidence they give; `tests/T06-037-hexa-admission.py` checks the same cases. */
import { expect, test } from "bun:test";
import { admission } from "../../src/js/onto/admission.js";

const identity = { slots: {}, check: "$Int" };
const check = (contract, data) => admission({ reads: { read: { contract } }, lists: {}, scope: [], identity }, {}).check("read", 1, data);

test("empty members are no evidence of a population", () => {
	const contract = { populations: { "App/Item": { rows: "item" } } };
	for (const item of [[], {}, "", 0, null])
		expect(check(contract, { rows: [{ item }] }).emptyTypes).toEqual(["App/Item"]);
	for (const item of [[0], { id: 1 }, "x"])
		expect(check(contract, { rows: [{ item }] }).emptyTypes).toEqual([]);
});

test("discriminators must be text", () => {
	const contract = { discriminator: "kind", unknown: "unknown item", cases: { 5: {}, None: {} } };
	for (const row of [{}, { kind: null }, { kind: 5 }])
		expect(() => check(contract, row)).toThrow(/^Invalid discriminator at kind$/);
});

test("discriminators select by their last name part", () => {
	const contract = { discriminator: "kind", unknown: "unknown item", cases: { Note: {} } };
	expect(check(contract, { kind: "crm.Note" }).document).toEqual({ kind: "crm.Note" });
	expect(() => check(contract, { kind: "crm.Task" })).toThrow(/^unknown item Task$/);
});

test("collections need not declare an empty type", () => {
	expect(check({ collections: [{ path: "rows" }] }, { rows: [] }).emptyTypes).toEqual([]);
});

const HOME_OR_CAR = { slots: {}, check: { $either: ["Home", "Car"] } };
const validate = (accept, ...claims) => admission({ reads: {}, lists: {}, identity,
	scope: [{ type: "CRM/Item", member: "Kind", accept, message: "kind {value} is unknown" }] }, {}).validate({
	instances: { b: { type: "CRM/Item" }, a: { type: "CRM/Item" }, other: { type: "CRM/Other" } },
	claims: claims.map(([s, p, v]) => ({ s, p, v })) });

test("scope accepts known discriminators", () => {
	validate(HOME_OR_CAR, ["a", "Kind", "Home"], ["b", "Kind", "Car"], ["other", "Kind", "Boat"]);
});

test("scope refuses unknown discriminators", () => {
	for (const [message, ...claims] of [
		["a: kind None is unknown"],
		["a: kind None is unknown", ["a", "Kind", null]],
		["a: kind 'Boat' is unknown", ["a", "Kind", "Boat"]],
		["a: kind false is unknown", ["a", "Kind", false]],
		['a: kind {"set":["Home",1]} is unknown', ["a", "Kind", { set: ["Home", 1] }]],
		["b: kind None is unknown", ["a", "Kind", "Home"], ["b", "Name", "Home"]],
		["a: kind 'Boat' is unknown", ["a", "Kind", "Home"], ["a", "Kind", "Boat"]],
	]) {
		let error;
		try { validate(HOME_OR_CAR, ...claims); } catch (caught) { error = caught; }
		expect(error?.message).toBe(message);
	}
});

test("scope reads a missing discriminator as null", () => {
	validate({ slots: {}, check: { $either: ["$Bool", "$Null"] } });
});

// EOF
