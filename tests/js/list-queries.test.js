import { expect, test } from "bun:test";
import { ViewOperator } from "../../src/js/onto/views.js";

test("source sorts are opt-in and explicit orders override a descending default", () => {
	const list = { read: "rows", sort: "by", direction: "reverse", sorts: { Name: "name" },
		sortDefault: "createdAt", sortDefaultDirection: "desc", sourceSorts: { Created: "createdAt" } };
	const operator = { views: { List: { list } }, reads: { rows: { list: { parameters: { reverse: { asc: false, desc: true } } } } } };
	const query = (...sort) => ViewOperator.prototype.compileQuery.call(operator, "List", { sort }).parameters;
	expect(query()).toEqual({ by: "createdAt", reverse: true });
	expect(query({ source: "Created" })).toEqual({ by: "createdAt", reverse: false });
	expect(query({ field: "Name" })).toEqual({ by: "name", reverse: false });
	for (const item of [{ source: "Name" }, { source: "Created", field: "Name" }, { source: "constructor" }])
		expect(() => query(item)).toThrow("Session.Unsortable");
});

test("required source filters intersect with explicit filters in either order", () => {
	const filters = {
		Due: { eq: { parameter: "due", requires: { kind: "Fixed", names: ["A", "B"] } } },
		Kind: { eq: { parameter: "kind" } }, Name: { in: { parameter: "names" } },
	};
	const operator = { views: { List: { list: { filters } } } };
	const query = (...and) => ViewOperator.prototype.compileQuery.call(operator, "List", { filter: { and } });
	const due = { field: "Due", eq: "2027-01-01" }, floating = { field: "Kind", eq: "Floating" };
	expect(query(due, { field: "Name", in: ["B", "C"] }).parameters).toEqual({ due: due.eq, kind: "Fixed", names: ["B"] });
	expect(query(due, floating).empty).toBe(true);
	expect(query(floating, due).empty).toBe(true);
	expect(query(floating).parameters).toEqual({ kind: "Floating" });
});
