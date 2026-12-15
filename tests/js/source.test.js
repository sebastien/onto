/** Spec-10 integration through a view with a host-fetched preparatory read. */
import { expect, test } from "bun:test";
import { ViewOperator } from "../../src/js/onto/index.js";

test("version 3 views expose direct changes and version 2 views reject them before transport", async () => {
	const script = `
import json, runpy
from onto.integrations.hexa import Operation
from onto.integrations.hexa.bundle import viewBundle
operator = runpy.run_path("tests/T06-017-hexa-bundle.py")["operator"]
remove = Operation("delete", "Source/Special", [], {"method": "DELETE", "path": "/records/{Id}"}, read="First")
print(json.dumps([viewBundle(operator()), viewBundle(operator({"remove": remove}))]))
`;
	const result = Bun.spawnSync(["uv", "run", "--quiet", "python", "-c", script], { stderr: "pipe" });
	if (result.exitCode) throw new Error(result.stderr.toString());
	const [plain, writable] = JSON.parse(result.stdout.toString());
	const calls = [];
	const options = { access: { fetch(name, key) {
		calls.push([name, key]);
		return { document: { rows: [{ id: key, name: "Example" }] }, source: "fixture" };
	} }, operations: { RequestSend(request) { calls.push(request); return { status: 204, data: null }; } } };
	const change = { type: "Source/Special", subject: { handle: "Special_a_2Fb" }, effect: "delete" };
	await expect(new ViewOperator(plain, options).changeSource(change)).rejects.toThrow("readonly");
	expect(calls).toEqual([]);
	const entry = await new ViewOperator(writable, options).changeSource(change);
	expect(entry.operations).toEqual([{ operation: "remove", slots: [], status: "applied" }]);
	expect(calls).toEqual([["First", "a/b"], { method: "DELETE", path: "/records/a%2Fb" }]);
});
