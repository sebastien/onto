/** Module: observations tests — conflict detection for spec-02 observation slots. */

import { expect, test } from "bun:test";
import { Model } from "../../src/js/onto/model.js";
import { OBSERVATIONS_FORMAT, reconcileObservations } from "../../src/js/onto/observations.js";

test("only overlapping, differing values from distinct sources conflict in a single-valued slot", () => {
	const person = "Example/Person";
	const model = new Model({ namespace: "Example", relations: {}, facets: {},
		types: { [person]: { kind: "entity", attrs: { Name: { multi: false }, Tags: { multi: true } } } } });
	const log = {
		format: OBSERVATIONS_FORMAT,
		obs: { ontology: "Example" },
		sources: { a: "source:A", alias: "source:A", b: "source:B" },
		instances: { first: { type: person }, second: { type: person } },
		retractions: [],
		claims: [
			{ s: "first", p: "Name", v: "Old", src: "a" },
			{ s: "first", p: "Name", v: "Alice", src: "alias", valid: "..2026-02-01" },
			{ s: "second", p: "Name", v: "Bob", src: "a", valid: "..2026-02-01" },
			{ s: "second", p: "Name", v: "Robert", src: "b", valid: "2026-02-02.." },
			{ s: "first", p: "Tags", v: "Staff", src: "a" },
			{ s: "first", p: "Tags", v: "Member", src: "b" },
			{ s: "first", p: "Name", v: "Alicia", src: "b", valid: "2026-02-01.." },
		].map((claim, index) => ({ ...claim, n: index + 1 })),
	};
	const state = reconcileObservations(model, log);
	expect(state.claims.map(claim => claim.n)).toEqual([2, 3, 4, 5, 6, 7]);
	expect(state.claims.filter(claim => claim.conflict).map(claim => claim.n)).toEqual([2, 7]);
});

// EOF
