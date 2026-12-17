/** Upstream route selection and the provenance of dated facts. */
import { expect, test } from "bun:test";
import { datedFacts, externalRoutes } from "../../src/js/onto/delivery.js";

test("captures never carry an encoded path traversal", () => {
	const select = externalRoutes({ prefix: "/api", routes: { "GET /doc/{}": { target: "/v1/doc/{}" } } });
	for (const value of ["..", "%2e%2E", "%2e%2e%2fadmin", "..%2f..%2Fadmin", "1%2f..%2fadmin", "1%5c%2e%2e", ".%2fadmin", "..%5Cadmin"])
		expect(select("GET", `/doc/${value}`)).toBeUndefined();
	for (const value of ["12", "a..b", "file.pdf", "%7B%22id%22%3A7%7D", "a%2fb", "a%2f..b"])
		expect(select("GET", `/doc/${value}`)).toBe(`/api/v1/doc/${value}`);
});

test("section sources match with or without a suffix", () => {
	const plan = { population: "p", member: "m", root: "r", separator: ":", date: "at" };
	const ids = (sources, source) => [...datedFacts({ ...plan, sources }, [{ value: "v", source, at: "2026-01-02T03:04" }], {})]
		.map(({ id, date }) => [id, date]);
	expect(ids([["section/", ""]], "crm:section/12")).toEqual([[12, "2026-01-02"]]);
	expect(ids([["section/", "/goals"]], "crm:section/12/goals")).toEqual([[12, "2026-01-02"]]);
	expect(ids([["section/", "/goals"]], "crm:section/12")).toEqual([]);
});

// EOF
