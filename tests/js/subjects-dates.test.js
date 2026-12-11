import { expect, test } from "bun:test";
import { typed } from "../../src/js/onto/types.js";
import { compareDates, dateValue, parseInterval } from "../../src/js/onto/values.js";
import { Model } from "../../src/js/onto/model.js";
import { BatchValidator } from "../../src/js/onto/store/validate.js";

test("partial dates preserve spelling, ordering and leap-year bounds", () => {
	const month = { kind: "builtin", builtin: "Date", precision: "Month" };
	expect(typed("2024-02", month)).toBe("2024-02");
	expect(() => typed("2024-02-01", month)).toThrow();
	expect(() => typed("2024-13", month)).toThrow();
	expect(parseInterval("2024-02")).toEqual(parseInterval("2024-02-01..2024-02-29"));
	expect(compareDates("2024-02", "2024-02-01")).toBeNull();
	expect(compareDates("2024-02", "2024-03")).toBe(-1);
});

test("facet eligibility and participant conditions use concrete types", () => {
	const model = new Model({ types: { Holding: { kind: "relation", association: true, roles: [{ role: "Asset", type: "House" }], attrs: {} }, House: { kind: "entity" }, Unit: { kind: "entity", base: "House" },
		Account: { kind: "entity" } }, facets: { House: [{ path: "Subject", name: "Subject" }],
		Holding: [{ name: "Title", path: "Title", conditions: [{ role: "Asset", type: "House" }] }] }, relations: {} });
	expect(model.isA("Unit", "Subject")).toBe(true);
	expect(model.isA("Account", "Subject")).toBe(false);
	const check = type => BatchValidator.prototype.conditions.call({ model }, [
		{ n: 1, s: "h", facet: "Title" }, { n: 2, s: "h", p: "Asset", v: { ref: "a" } }
	], { obs: {}, sources: {}, instances: { h: { type: "Holding" }, a: { type } } });
	expect(() => check("Unit")).not.toThrow();
	expect(() => check("Account")).toThrow();
});

test("invalid dates name the date, as in Python", () => {
	expect(() => dateValue("2024-13", "?")).toThrow("Invalid date '2024-13'");
	expect(() => dateValue("2023-02-29", "?")).toThrow("Invalid date '2023-02-29'");
	expect(() => dateValue("2024", "Month")).toThrow("Expected Month precision for '2024'");
	expect(() => typed("2024-03..2024-02", { kind: "range", element: { kind: "builtin", builtin: "Date", precision: "?" } }))
		.toThrow("Range '2024-03..2024-02' has its low bound above its high bound");
});

test("a participant condition names the participant that contradicts it", () => {
	const model = new Model({ types: { Holding: { kind: "relation", association: true, roles: [{ role: "Asset", type: "House" }], attrs: {} }, House: { kind: "entity" }, Account: { kind: "entity" } },
		facets: { Holding: [{ name: "Title", path: "Title", conditions: [{ role: "Asset", type: "House" }] }] }, relations: {} });
	expect(() => BatchValidator.prototype.conditions.call({ model }, [
		{ n: 1, s: "h", facet: "Title" }, { n: 2, s: "h", p: "Asset", v: { ref: "a" } }
	], { obs: {}, sources: {}, instances: { h: { type: "Holding" }, a: { type: "Account" } } }))
		.toThrow("'h' has facet 'Title', which applies when Asset is of type House, but states Asset a of type Account");
});

test("a reference typed by a facet implies it, and its conditions apply", () => {
	// As `modelJson` writes `CONDITIONED` of T01-016, with validation facts.
	const model = new Model({
		types: { "A/Party": { kind: "entity", attrs: { Status: { multi: false } } }, "A/Task": { kind: "entity", attrs: {} },
			"A/Bookmark": { kind: "entity", attrs: { Target: { multi: false, ref: "A/Subject" } } },
			"A/Assignment": { kind: "relation", association: true, roles: [{ role: "Work", type: "A/Task" }, { role: "Target", type: "A/Subject" }], attrs: {} } },
		relations: { "A/Task.concerns.A/Subject": { verb: "concerns", inverse: "hasTask", participants: [{ role: "Task", type: "A/Task" }, { role: "Subject", type: "A/Subject" }], attrs: {} } },
		facets: { "A/Party": [{ name: "Subject", path: "A/Subject", attrs: { Label: { multi: false } }, conditions: [{ attr: "Status", value: "Active" }] }] },
	});
	const instances = { t: { type: "A/Task" }, x: { type: "A/Party" }, b: { type: "A/Bookmark" }, a: { type: "A/Assignment" } };
	const check = (status, reference, src) => BatchValidator.prototype.conditions.call({ model }, [
		{ n: 1, s: "x", p: "Status", v: status, ...(src ? { src } : {}) }, { n: 2, ...reference },
	], { obs: {}, sources: { o: "other" }, instances });
	const references = [{ rel: "A/Task.concerns.A/Subject", roles: { Task: "t", Subject: "x" } }, { s: "b", p: "Target", v: { ref: "x" } },
		{ s: "a", p: "Target", v: { ref: "x" } }];
	for (const reference of references) {
		expect(() => check("Active", reference)).not.toThrow();
		expect(() => check("Closed", reference)).toThrow("'x' has facet 'Subject', which applies when Status is Active, but states Status Closed");
		expect(() => check("Closed", reference, "o")).not.toThrow();
	}
});
