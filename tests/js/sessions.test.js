/** Module: sessions — a JavaScript session's changes to members another system links (spec-09 "Changes"), over the
 * JavaScript store, as tests/T09-002-session-home-links.py checks the Python session. */

import { beforeAll, expect, test } from "bun:test";
import { Session, SessionViewOperator, keyQuery } from "../../src/js/onto/sessions.js";
import { ObservationStore } from "../../src/js/onto/store/store.js";
import { sqlite } from "./sqlite.js";

const SCOPE = "adviser-app", COMPANY = "Company_ACM", PARTITION = `Issuer/${COMPANY}`;
const DIVIDENDS = ["Dividend_Exchange_2FDividend_2FD1", "Dividend_Exchange_2FDividend_2FD2"];
let BUNDLE;

beforeAll(() => {
	// NOTE: The exchange produces dividends and fills their Payer role, so a company's partition cannot state that link.
	const store = "@store Issuers rev=1 edit=edit:adviser-app\\n@use Finance as F\\n@system Exchange -> Finance\\n\\n@partition Issuer(company: F/Company)\\n  dividends: F/Dividend = company <- Payer\\n";
	const script = `import json; from tests.store import OPS, checked; print(json.dumps(OPS.bundle(checked("${store}"))))`;
	const run = Bun.spawnSync(["uv", "run", "--quiet", "python", "-c", script], { stderr: "pipe" });
	if (run.exitCode !== 0) throw new Error(run.stderr.toString());
	BUNDLE = JSON.parse(run.stdout.toString());
});

/** A session over the exchange's view of a company and its two dividends, appending to a JavaScript store. */
function session(bodies) {
	const store = new ObservationStore(BUNDLE, { storageFor: () => sqlite(), authorize: () => ({ scope: SCOPE, principal: "user:adviser" }) });
	const operator = { store: BUNDLE, storeName: "Issuers", scope: SCOPE, system: "Exchange", targetModel: { namespace: "Finance" },
		access: { storeAppend: (partition, body) => (bodies.push(body), store.append({}, partition, body)) } };
	operator.subjectOf = SessionViewOperator.prototype.subjectOf.bind(operator);
	operator.claimHolder = SessionViewOperator.prototype.claimHolder.bind(operator);
	const item = new Session(operator, { newId: () => "r1" });
	item.state = { instances: { [COMPANY]: { type: "Finance/Company" }, ...Object.fromEntries(DIVIDENDS.map(handle => [handle, { type: "Finance/Dividend" }])) },
		claims: DIVIDENDS.map((handle, index) => ({ n: index + 1, s: handle, p: "Payer", v: { ref: COMPANY }, src: "x" })) };
	return [item, store];
}

test("a batch carries only the links that home its subjects", async () => {
	const bodies = [], [item, store] = session(bodies);
	const { statements: [statement] } = await item.change({ claims: [{ s: DIVIDENDS[0], p: "Audit.Checked", v: true, version: 0 }] });
	expect([statement.result, statement.partition]).toEqual(["applied", PARTITION]);
	expect(bodies.map(body => body.links)).toEqual([[{ s: DIVIDENDS[0], p: "Payer", v: { ref: COMPANY } }]]);
	const { entries } = await store.log({}, PARTITION);
	expect(entries.filter(entry => entry.kind === "link").map(entry => entry.s)).toEqual([DIVIDENDS[0]]);
});

test("a host's key query sends the list read with the keys an index finds, and only its answer", async () => {
	const script = "import json; from tests.store import BUNDLE, EXAMPLE_BATCH; print(json.dumps({'bundle': BUNDLE, 'batch': EXAMPLE_BATCH}))";
	const run = Bun.spawnSync(["uv", "run", "--quiet", "python", "-c", script], { stderr: "pipe" });
	const { bundle, batch } = JSON.parse(run.stdout.toString());
	const server = { server: true };
	const store = new ObservationStore(bundle, { storageFor: () => sqlite(), authorize: () => ({ scope: SCOPE, principal: "user:adviser" }),
		authorizeServer: request => request === server ? { scope: SCOPE, principal: "server:app" } : null });
	await store.append({}, "Client/Person_U1", { requestId: "r1", observations: batch });
	const sent = [], send = async request => (sent.push(request), { status: 200, data: { rows: [] } });
	const run2 = keyQuery(store, server, send, anchor => anchor.startsWith("Person_") ? anchor.slice("Person_".length) : null);
	const request = { method: "POST", path: "/contacts/search", body: { page: 0, ids: null } };
	const keys = { index: "ClientChecks", filter: { eq: ["checks.Confirmed", true] }, mode: "include", parameter: "ids", limit: 3, at: ["body", "ids"] };
	expect(await run2({ read: "search", request, keys })).toEqual({ status: 200, data: { rows: [] } });
	expect(sent).toEqual([{ method: "POST", path: "/contacts/search", body: { page: 0, ids: ["U1"] } }]);
	expect(await run2({ read: "search", request, keys: { ...keys, filter: { eq: ["checks.Confirmed", false] } } })).toEqual({ status: 200, data: null, empty: true });
	await expect(run2({ read: "search", request, keys: { ...keys, limit: 0 } })).rejects.toMatchObject({ reason: "KeySetTooLarge" });
	expect(sent.length).toBe(1);
});

// -----------------------------------------------------------------------------
//
// SYSTEM UPDATES
//
// -----------------------------------------------------------------------------

const SURNAME = "Person.Name.Surname", EDIT = { p: "Name.Surname", was: "Ngata", v: "Jones" };
let PAGE;

beforeAll(() => {
	const script = "import json; from tests.sessions import CLIENT, CONTACT, SCOPE, newStore, operator; from onto.integrations.hexa.sessions import sessionBundle; "
		+ "print(json.dumps({'bundle': sessionBundle(operator(newStore())), 'client': CLIENT, 'contact': CONTACT, 'scope': SCOPE}))";
	const run = Bun.spawnSync(["uv", "run", "--quiet", "python", "-c", script], { stderr: "pipe" });
	if (run.exitCode !== 0) throw new Error(run.stderr.toString());
	PAGE = JSON.parse(run.stdout.toString());
});

/** An opened client page whose host edits the contact's surname and mobile phone; `update` is its `systemUpdate`. */
async function page(update) {
	const { client, scope } = PAGE, bundle = structuredClone(PAGE.bundle), contact = { ...PAGE.contact }, edits = [], reads = [];
	bundle.views.ClientPage.rootUpdates = { "Name.Surname": "contact.surname" };
	bundle.views.ClientPhones.rootUpdates = { "Phones[Mobile].Number": "contact.mobile" };
	const access = { rootHandle: () => client, describe: () => ({}), fetch: (step, value) => (reads.push(value), { document: { ...contact }, source: "crm:contact" }),
		storeRead: async body => ({ results: body.reads.map(() => ({ error: "missing", status: 404 })) }), storeAppend: async () => { throw new Error("unexpected append"); },
		...(update ? { systemUpdate: async (...call) => (edits.push(call), update(contact, ...call)) } : {}) };
	const item = new Session(new SessionViewOperator(bundle, { scope, access }));
	await item.open("ClientPage", { contactId: "c-21" });
	const change = async (...claims) => (await item.change({ claims: claims.map(claim => ({ s: client, ...claim })) })).statements.map(({ result, reason }) => reason ? [result, reason] : result);
	const value = field => item.report.facts.find(fact => fact.field === field)?.value;
	return { item, change, value, edits, reads, contact };
}

const save = (contact, name, key, was, v) => { contact.familyName = v; return { result: "applied" }; };

test("a reviewed edit of the root goes to the host by name, and the page reads the system again", async () => {
	const { item, change, value, edits, reads } = await page(save);
	expect(item.report.facts.filter(fact => fact.holder === "Crm" && fact.writable).map(fact => fact.field)).toEqual([SURNAME]);
	expect(await change(EDIT)).toEqual(["applied"]);
	expect(edits).toEqual([["contact.surname", "c-21", "Ngata", "Jones"]]);
	expect([value(SURNAME), reads]).toEqual(["Jones", ["c-21", "c-21"]]);
});

test("an edit of a value the page no longer shows never reaches the host", async () => {
	const { change, edits, reads } = await page(save);
	expect(await change({ ...EDIT, was: "Smith" })).toEqual(["conflict"]);
	expect([edits, reads]).toEqual([[], ["c-21"]]);
});

test("an edit without its seen value, or with claim metadata, is rejected before the host", async () => {
	const { change, edits } = await page(save);
	const { was, ...unseen } = EDIT, { v, ...unset } = EDIT;
	for (const claim of [unseen, unset, { ...EDIT, src: "me" }, { ...EDIT, version: 0 }]) expect(await change(claim)).toEqual([["rejected", "operation.change"]]);
	expect(edits).toEqual([]);
});

test("only the declared member of the opened root, alone in its change set, is writable", async () => {
	const { item, change, edits } = await page(save);
	expect(await change({ p: "Name.GivenNames", was: "Aroha", v: "Ana" })).toEqual(["readonly"]);
	expect(await change(EDIT, { p: "Name.GivenNames", was: "Aroha", v: "Ana" })).toEqual(["readonly", "readonly"]);
	expect(await change({ ...EDIT, s: "Person_Crm_2FContact_2Fother" })).toEqual([["rejected", "type"]]);
	const { statements } = await item.change({ retractions: [{ s: PAGE.client, p: EDIT.p }] });
	expect(statements.map(item => item.result)).not.toContain("applied");
	expect(edits).toEqual([]);
});

test("without the host hook, a declared edit stays read-only", async () => {
	const { item, change } = await page(null);
	expect(item.report.facts.some(fact => fact.holder === "Crm" && fact.writable)).toBe(false);
	expect(await change(EDIT)).toEqual(["readonly"]);
});

test("a keyed edit does not make the collection's other elements writable", async () => {
	const { item, change, edits } = await page((contact, name, key, was, v) => { contact.mobilePhone = v; return { result: "applied" }; });
	await item.open("ClientPhones", { contactId: "c-21" });
	const was = PAGE.contact.mobilePhone;
	expect(item.report.facts.filter(fact => fact.writable && fact.holder === "Crm").map(fact => fact.member)).toEqual(["Phones[Mobile].Number"]);
	expect(await change({ p: "Phones[Mobile].Number", was, v: "0215550199" })).toEqual(["applied"]);
	expect(edits).toEqual([["contact.mobile", "c-21", was, "0215550199"]]);
	expect(item.report.facts.find(fact => fact.member === "Phones[Mobile].Number").value).toBe("0215550199");
});

test("a host's refusal is the statement's result, and keeps what the page shows", async () => {
	const { change, value, reads } = await page(() => ({ result: "rejected", reason: "forbidden" }));
	expect(await change(EDIT)).toEqual([["rejected", "forbidden"]]);
	expect([value(SURNAME), reads]).toEqual(["Ngata", ["c-21"]]);
});

test("an edit whose outcome is unknown reads the system again", async () => {
	for (const result of ["uncertain", "unconfirmed"]) {
		const { change, value, reads } = await page((...call) => (save(...call), { result }));
		expect(await change(EDIT)).toEqual([result]);
		expect([value(SURNAME), reads.length]).toEqual(["Jones", 2]);
	}
});

test("a notice before a view is opened concerns nothing", async () => {
	const item = new Session({ access: {} });
	expect(await item.notice({ records: [{ type: "Crm/Contact", key: "c-21" }] })).toBeNull();
});

// EOF
