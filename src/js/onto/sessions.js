/**
 * Module: sessions — page views over a system's reads and an observation store, and changes routed to each slot's
 * holder (spec-09 Sessions), as `integrations/hexa/sessions.py`, from a session bundle (`onto.view-bundle/3`).
 *
 * A `SessionViewOperator` plans a view as `ViewOperator` does for its system, then gives the obligations on slots the
 * store holds to store reads of the partition kinds that reach them. A `Session` keeps the state of the view it opened
 * and routes a change set: store slots to their home partitions, reviewed root edits to their system host.
 *
 * The host adds two functions to a view host's: `storeRead(body)`, a batch read of partitions, and
 * `storeAppend(partition, body)`, an append, such as a store client's `stateMany` and `append`. A refusal is a
 * `StoreError`; any other failure is an append without an answer.
 */

import { claimSlot } from "./observations.js";
import { commandControls } from "./commands.js";
import { correctionValue } from "./drafts.js";
import { PopulationPages, SessionCache } from "./paging.js";
import { bindStage } from "./transitions.js";
import { StoreError } from "./store/errors.js";
import { ORIGIN_SHARED, ORIGIN_STORE, elementPath, handleKey, holds, isA, originOf, related, unkeyedPath } from "./store/origins.js";
import { canonicalNumber, encodeKey, handleOf, jsonEqual, referenceHandles, valueKey } from "./values.js";
import { conditionHolds } from "./vocabulary.js";
import { Evidence, SESSION_BUNDLE_FORMAT, ViewOperator, ViewReadError, readWaves } from "./views.js";

// -----------------------------------------------------------------------------
//
// DEFINITIONS
//
// -----------------------------------------------------------------------------

const SLOT_KEYS = ["s", "p", "facet", "exists", "rel", "roles", "ctx"];
/** The outcomes of a system write after which its record may have changed. */
const WRITTEN = ["applied", "uncertain", "unconfirmed"];
const pick = (item, keys) => Object.fromEntries(keys.filter(key => Object.hasOwn(item, key)).map(key => [key, item[key]]));
/** A slot's identity: subject, member and context (spec-02). */
const slotKey = item => claimSlot(pick(item, SLOT_KEYS));

/** A UUID of version 7: its first 48 bits the time in milliseconds, the rest random (RFC 9562). */
export function uuid7(now = Date.now()) {
	const bytes = crypto.getRandomValues(new Uint8Array(16));
	for (let index = 0; index < 6; index++) bytes[index] = Math.floor(now / 2 ** (8 * (5 - index))) % 256;
	bytes[6] = (bytes[6] & 0x0f) | 0x70;
	bytes[8] = (bytes[8] & 0x3f) | 0x80;
	const hex = [...bytes].map(byte => byte.toString(16).padStart(2, "0")).join("");
	return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

// -----------------------------------------------------------------------------
//
// OPERATIONS
//
// -----------------------------------------------------------------------------

/** Plan and retrieve page views over one system's reads and a store (spec-09 "Page views"). */
export class SessionViewOperator extends ViewOperator {
	/** `bundle` is a session bundle; `scope` the store's scope, which its own handles carry. */
	constructor(bundle, { scope, ...options }) {
		if (bundle.format !== SESSION_BUNDLE_FORMAT) throw new Error(`expected ${SESSION_BUNDLE_FORMAT}`);
		super(bundle, options);
		this.store = bundle.store;
		this.scope = scope;
		this.system = bundle.source.namespace;
		this.storeName = this.store.store;
		this.qualifications = new Map();
		this.controls = new Map();
		for (const [name, view] of Object.entries(this.views))
			if (view.controls) this.controls.set(name, commandControls(view.controls));
		for (const view of Object.values(this.views)) for (const plan of Object.values(view.systemEdits ?? {})) {
			if (plan.qualify) this.qualifications.set(plan, bindStage(plan.qualify));
		}
		this.kinds = Object.fromEntries(this.store.kinds.map(kind => [kind.kind, kind]));
	}

	// -- Holders -----------------------------------------------------------------

	/** The origin of the instances of `type` a view reaches: the system when it produces the type, else the store. */
	typeOrigin(type) {
		return (this.store.origins[type]?.systems ?? []).includes(this.system) ? this.system : ORIGIN_STORE;
	}

	/** Who holds a field of instances of `subjectType` (spec-09 "Holders"). */
	fieldHolder(subjectType, field) {
		const claim = field.relation ? { rel: field.relation } : { p: field.member };
		return holds(this.store, this.typeOrigin(subjectType), subjectType, claim) ? this.storeName : this.system;
	}

	/** The keyed elements of a field the system fills for its instances, when the store holds its others (spec-09 "Keyed elements"). */
	keyedHolders(subjectType, field) {
		if (field.relation || this.typeOrigin(subjectType) !== this.system) return {};
		const found = {};
		for (const system of this.store.systems) {
			if (system.name !== this.system) continue;
			for (const [target, filled] of Object.entries(system.types)) {
				if (!related(this.store, subjectType, target)) continue;
				for (const path of filled.attrs.map(elementPath)) if (path.includes("[") && unkeyedPath(path) === field.member) found[path] = this.system;
			}
		}
		return Object.fromEntries(Object.entries(found).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0));
	}

	/** Who holds the slot a claim states, by its subject's origin; null when the subject has no origin. */
	claimHolder(claim, instances) {
		const subject = this.subjectOf(claim), type = instances[subject]?.type;
		const origin = type ? originOf(this.store, subject, type, this.scope) : null;
		if (origin === null) return null;
		if (holds(this.store, origin, type, claim)) return this.storeName;
		return origin === ORIGIN_SHARED || origin === this.system ? this.system : origin;
	}

	/** A statement's subject: its `s`, a binary relation's first participant, an identity link's first handle. */
	subjectOf(claim) {
		if (Object.hasOwn(claim, "s")) return claim.s;
		if (Object.hasOwn(claim, "rel")) return claim.roles[this.targetModel.get(claim.rel).participants[0].role];
		return (claim.same ?? claim.distinct)[0];
	}

	// -- Planning ----------------------------------------------------------------

	/** The view's populations a store's partitions hold: alias -> [kind, the kind's population, the anchor's alias]. */
	matched(rooted) {
		const found = {};
		for (const [alias, population] of Object.entries(rooted.populations)) {
			const kind = this.store.kinds.find(item => isA(this.store, population.type, item.root.type));
			if (kind) found[alias] = [kind.kind, kind.root.name, alias];
		}
		let changed = true;
		while (changed) {
			changed = false;
			for (const [alias, path] of Object.entries(rooted.paths)) {
				const hop = path.find(item => item.population === alias && item.test === undefined);
				if (Object.hasOwn(found, alias) || !hop || !Object.hasOwn(found, hop.parent)) continue;
				const [kindName, parentName, anchor] = found[hop.parent], type = rooted.populations[alias].type;
				for (const population of this.kinds[kindName].populations) {
					const link = population.link;
					const follows = hop.field.relation ? link.rel === hop.field.relation : link.slot === hop.field.member && link.on === (hop.reverse ? "member" : "parent");
					if (population.parent === parentName && follows && (isA(this.store, type, population.type) || isA(this.store, population.type, type))) {
						found[alias] = [kindName, population.name, anchor];
						changed = true;
						break;
					}
				}
			}
		}
		return found;
	}

	/** Give the store the obligations on slots it holds: store reads, holders and writability (spec-09 "Results"). */
	storePlan(view, fields, result) {
		const rooted = this.views[view], matched = this.matched(rooted), pages = rooted.pages ?? {};
		const providers = new Map(result.steps.map(step => [step.step, step.requires]));
		const later = Math.max(-1, ...readWaves([...providers.keys()], providers).values()) + 1;
		const steps = new Map(), selections = new Map(), populations = new Map();
		const storeStep = alias => {
			const [kindName, populationName, anchor] = matched[alias];
			const name = anchor === rooted.root ? `store:${kindName}` : `store:${kindName}:${anchor}`;
			if (!steps.has(name)) steps.set(name, { step: name, kind: "store", partitionKind: kindName, anchor, wave: anchor === rooted.root ? 0 : later });
			if (!populations.has(name)) populations.set(name, {});
			populations.get(name)[populationName] = alias;
			return name;
		};
		const select = (alias, member) => {
			if (!Object.hasOwn(matched, alias)) return null;
			const name = storeStep(alias), key = valueKey([name, matched[alias][1]]);
			if (!selections.has(key)) selections.set(key, [name, matched[alias][1], new Set()]);
			selections.get(key)[2].add(member);
			return name;
		};
		const wanted = this.select(view, fields);
		const holders = {}, writable = {}, unhomed = new Set(), keyedHolders = {};
		for (const [spelling, key] of Object.entries(wanted)) {
			const { population: alias, field } = rooted.selections[key];
			const holder = holders[spelling] = this.fieldHolder(rooted.populations[alias].type, field);
			const attr = field.relation ? undefined : this.targetModel.lookup(field.owner, field.member);
			const mixed = matched[alias] && matched[alias][2] !== alias && holder === this.system && holds(
				this.store, ORIGIN_STORE, rooted.populations[alias].type, field.relation ? { rel: field.relation } : { p: field.member });
			writable[spelling] = (holder === this.storeName || !!mixed) && !attr?.derived;
			if (holder !== this.storeName && !mixed) continue;
			const keyed = this.keyedHolders(rooted.populations[alias].type, field);
			if (Object.keys(keyed).length) keyedHolders[spelling] = keyed;
			const supplier = select(alias, field.member);
			const path = result.paths[spelling];
			rooted.paths[path.objectPopulation ?? alias].forEach((hop, index) => {
				const route = path.hops[index];
				if (hop.test !== undefined) return;
				// NOTE: A member's own link is selected with it; a parent's link, with the parent.
				const owner = hop.reverse ? hop.population : hop.parent;
				if (route.supplier && matched[owner] && matched[owner][2] !== owner && hop.reverse) {
					route.supplier = [route.supplier, select(owner, hop.field.relation || hop.field.member)];
				} else if (route.supplier === null && this.fieldHolder(rooted.populations[owner].type, hop.field) === this.storeName) {
					route.supplier = select(owner, hop.field.relation ? hop.field.relation : hop.field.member);
					if (Object.hasOwn(matched, hop.population)) select(hop.population, "exists");
				}
			});
			// NOTE: A field whose keyed elements a system fills keeps that system's supplier beside the store's.
			const systemSupplier = mixed || Object.hasOwn(keyedHolders, spelling) ? result.fields[spelling] : null;
			result.fields[spelling] = systemSupplier ? (supplier ? [systemSupplier, supplier] : systemSupplier) : supplier;
			if (supplier === null) unhomed.add(spelling);
		}
		const stored = new Set(Object.entries(holders).filter(([spelling, holder]) => holder === this.storeName && !Object.hasOwn(keyedHolders, spelling)).map(([spelling]) => spelling));
		result.gaps = [...result.gaps.filter(gap => !stored.has(gap.field)),
			...[...unhomed].sort().map(spelling => ({ field: spelling, reason: "Store.Unhomed", stoppedAt: rooted.selections[wanted[spelling]].field.path }))];
		for (const [name, populationName, members] of selections.values()) {
			const step = steps.get(name), alias = populations.get(name)[populationName], kind = this.kinds[step.partitionKind];
			const slots = [...members].filter(member => member !== "exists").sort();
			const entry = populationName === kind.root.name ? { s: "{anchor}", slots }
				: { population: populationName, slots, ...(Object.hasOwn(pages, alias) ? { page: { size: pages[alias] } } : {}) };
			(step.select ??= []).push(entry);
		}
		result.storeSteps = [...steps.values()];
		result.holders = holders;
		result.writable = writable;
		result.keyedHolders = keyedHolders;
		return result;
	}

	/** Plan a view's system reads and store reads, with each field's holder and writability. */
	async plan(view, seed, fields = null) {
		const planned = await super.plan(view, seed, fields);
		new PopulationPages(this, this.views[view], planned).describe(planned);
		const result = this.storePlan(view, fields, planned);
		result.steps = [...result.steps, ...result.storeSteps];
		delete result.storeSteps;
		return result;
	}

	// -- Retrieval ---------------------------------------------------------------

	/** One wave's store reads, one per partition of each step's anchors, with the step and anchor of each. */
	static storeRequests(steps, anchorsOf) {
		const reads = [], owners = [];
		for (const step of steps) for (const anchor of anchorsOf(step)) {
			reads.push({ partition: `${step.partitionKind}/${anchor}`, select: step.select.map(entry => entry.s === "{anchor}" ? { ...entry, s: anchor } : entry) });
			owners.push([step, anchor]);
		}
		return [reads, owners];
	}

	/** Run the store reads of the first wave, the system's reads, then the later store reads, and keep each claim from its slot's holder. */
	async runReads(view, seed, fields = null, options = {}) {
		const rooted = this.views[view];
		const planned = await super.plan(view, seed, fields);
		// NOTE: When `rootHandle` gives the root's handle from the seed, the root's store read needs no system read.
		const early = planned.root.handle;
		const first = early ? this.storePlan(view, fields, structuredClone(planned)).storeSteps.filter(step => step.wave === 0) : [];
		let [reads, owners] = SessionViewOperator.storeRequests(first, () => [early]);
		const { cache = new SessionCache(), depths, ...rest } = options, storeRead = body => this.access.storeRead(body);
		const answers = await cache.answers(reads, storeRead), pages = new PopulationPages(this, rooted, planned, depths);
		pages.describe(planned);
		let [result, state, outcomes] = await super.runReads(view, seed, fields, { ...rest, cache, planned, requests: pages.requests,
			pageOutput: (...output) => pages.output(...output) });
		result = this.storePlan(view, fields, result);
		// NOTE: A list view's rows each anchor their partitions, read once its list read gave them (spec-09 "Rows").
		const roots = Object.hasOwn(result, "rows") ? result.rows.map(row => row.handle) : result.root.handle ? [result.root.handle] : [];
		let graph = null;
		const anchorsOf = step => {
			if (step.anchor === rooted.root) return roots;
			graph ??= new Evidence(this.targetModel, state);
			return [...new Set(roots.flatMap(root => graph.walk(rooted, step.anchor, root, () => null)[0].map(([bindings]) => bindings[step.anchor])))];
		};
		const done = new Set(first.map(step => step.step));
		const [later, laterOwners] = SessionViewOperator.storeRequests(result.storeSteps.filter(step => !done.has(step.step)), anchorsOf);
		answers.push(...await cache.answers(later, storeRead));
		reads = [...reads, ...later];
		owners = [...owners, ...laterOwners];
		const kept = holder => holder === this.system || holder === null;
		const claims = state.claims.filter(claim => kept(this.claimHolder(claim, state.instances)));
		const offAuthority = state.claims.filter(claim => !kept(this.claimHolder(claim, state.instances)));
		result.steps = [...result.steps, ...result.storeSteps];
		delete result.storeSteps;
		result.store = { versions: new Map(), homes: {}, ordinal: Math.max(0, ...state.claims.map(claim => claim.n)) };
		result.pages = pages.cursors;
		result.offAuthority = offAuthority;
		state = { ...state, instances: { ...state.instances }, claims, retractions: [] };
		owners.forEach(([step, anchor], index) => this.addStore(result, state, outcomes, step, anchor, reads[index], answers[index]));
		return [result, state, outcomes];
	}

	/** Accumulate one selection, preserving its generation and snapshot for continuation. */
	addStore(result, state, outcomes, step, anchor, read, answer) {
		const call = { step: step.step, partition: read.partition };
		const status = !Object.hasOwn(answer, "error") ? "ok" : answer.status === 404 ? "empty" : "unavailable";
		if (!outcomes.has(step.step)) outcomes.set(step.step, []);
		outcomes.get(step.step).push({ handles: new Set([anchor]), status, emptyTypes: [] });
		if (status !== "ok") {
			result.calls.push({ ...call, status });
			if (status === "unavailable") result.gaps.push({ ...call, reason: `Store.${answer.error}` });
			return;
		}
		const { store } = result, data = answer.observations, generation = answer.generation ?? 1;
		result.calls.push({ ...call, status, head: answer.head, generation });
		for (const [handle, item] of Object.entries(data.instances)) if (!Object.hasOwn(state.instances, handle)) state.instances[handle] = { type: item.type };
		for (const given of data.claims) {
			const claim = { ...given, n: ++store.ordinal };
			store.homes[this.subjectOf(claim)] = read.partition;
			(this.claimHolder(claim, state.instances) === this.storeName ? state.claims : result.offAuthority).push(claim);
		}
		for (const slot of answer.versions) store.versions.set(slotKey(slot), slot.version);
		for (const [population, after] of Object.entries(answer.pages ?? {})) {
			const matched = this.matched(this.views[result.view]);
			const [alias] = Object.entries(matched).find(([, [kind, name]]) => kind === step.partitionKind && name === population);
			const pages = result.pages[alias] ??= {};
			const key = Object.hasOwn(pages, step.step) ? `${step.step}:${anchor}` : step.step;
			pages[key] = { ...call, generation, asOf: read.asOf ?? answer.head, after };
		}
	}

	/** A view's report, with each fact's holder, partition and version, and the state it was projected from. */
	async open(view, seed, fields = null, options = {}) {
		const [result, state, outcomes] = await this.runReads(view, seed, fields, options);
		return [this.projectSession(result, state, outcomes), state];
	}

	/** Project the held pages without changing reports already returned. */
	projectSession(held, state, outcomes) {
		const view = held.view, result = { ...held, pages: structuredClone(held.pages), calls: [...held.calls],
			gaps: [...held.gaps], offAuthority: [...held.offAuthority] };
		result.format = "onto.view-report/1";
		[result.facts, result.coverage] = this.project(state, result, outcomes);
		const rooted = this.views[view], store = result.store;
		delete result.store;
		for (const fact of result.facts) {
			const { field } = rooted.selections[this.select(view, [fact.field])[fact.field]];
			const member = fact.member ?? field.member;
			// NOTE: A fact's holder is its own slot's: a keyed field's elements may have different holders.
			fact.holder = field.relation ? result.holders[fact.field] : this.claimHolder({ s: fact.subject, p: member }, state.instances) ?? result.holders[fact.field];
			fact.writable = fact.holder === this.storeName && result.writable[fact.field];
			if (fact.holder === this.system && fact.subject === result.root.handle && member && !fact.conflict)
				fact.writable = Boolean(this.access.systemUpdate && Object.hasOwn(rooted.rootUpdates ?? {}, elementPath(member)));
			if (fact.holder === this.storeName) {
				const slot = { s: fact.subject, p: member, ...(Object.hasOwn(fact, "ctx") ? { ctx: fact.ctx } : {}) };
				fact.partition = store.homes[fact.subject] ?? null;
				fact.version = store.versions.get(slotKey(slot)) ?? 0;
			}
		}
		return result;
	}

	/** Explain the reads and facts of a view, each fact with its holder, and the store's with partition and version. */
	async report(view, seed, fields = null, options = {}) {
		return (await this.open(view, seed, fields, options))[0];
	}
}

/** A client's session: the state of the view it opened, and changes routed to each slot's holder (spec-09 "Changes"). */
export class Session {
	/** `newId()` gives request IDs and new handles' keys; UUIDs of version 7 by default. */
	constructor(operator, { newId = () => uuid7() } = {}) {
		this.operator = operator;
		this.newId = newId;
		this.report = null;
		this.state = null;
		this.opened = null;
		this.cache = new SessionCache();
	}

	/** A handle for a new instance of `type`, source-qualified in the store's scope, so that its origin is the store (spec-09 "Origins"). */
	newHandle(type) {
		const short = type.slice(type.lastIndexOf("/") + 1);
		return `${short}_${encodeKey(`${this.operator.scope}/${short}/${this.newId()}`)}`;
	}

	/** Read a view and keep its state. */
	async open(view, seed, fields = null, options = {}) {
		return this.load([view, seed, fields, options], new SessionCache());
	}

	/** Read a view and hold it as the opened one, with the outputs `cache` has, as many pages deep as `depths` says. */
	async load(opened, cache, depths = new Map()) {
		const [view, seed, fields, options] = opened;
		const [result, state, outcomes] = await this.operator.runReads(view, seed, fields, { ...options, cache, depths });
		this.report = this.operator.projectSession(result, state, outcomes);
		Object.assign(this, { opened, cache, depths, continued: [], result, state, outcomes });
		await this.resolveEdits();
		return this.report;
	}

	/** A list can gain a row which wasn't in any held bindings. */
	affected([name, value], output, records, kinds) {
		const read = this.operator.reads[name];
		if (read.list) {
			const types = new Set([read.list.rows, ...Object.keys(value.parameters).map(key => read.list.parameters[key]?.of)]);
			return records.some(record => types.has(record.type))
				|| this.operator.store.indexes.some(index => index.name === value.keys?.index && kinds.has(index.kind));
		}
		return records.some(({ type, key, created }) => {
			// NOTE: No held output can name a record that did not exist, so a created one concerns what may produce its type.
			if (created && (read.provides?.path === type || read.bindings.some(id => this.operator.bundle.bindings[id].scopes.some(scope => scope.type === type))))
				return true;
			const handle = `${type.split("/").at(-1)}_${encodeKey(String(key))}`;
			return (type === read.input.path && String(key) === String(value)) || output.logs?.some(log => log.instances[handle]?.type === type);
		});
	}

	/** Invalidate affected reads, then rebuild the view up to its held page depths. */
	async notice(notice) {
		if (!this.opened) return this.report;
		if (!Object.hasOwn(notice, "records") && !Object.hasOwn(notice, "partitions") && this.operator.access.noticeRecords)
			notice = { records: this.operator.access.noticeRecords(notice) };
		const { records = [], partitions = [] } = notice;
		const { system, store } = this.cache;
		const kinds = new Set(partitions.map(p => p.split("/")[0]));
		const previous = new Map([...system].filter(([key, output]) => !this.affected(JSON.parse(key), output, records, kinds)));
		const held = new Map([...store].filter(([key]) => !partitions.includes(JSON.parse(key).partition)));
		if (previous.size === system.size && held.size === store.size) return this.report;
		return this.refresh(new SessionCache(previous, held), this.depths);
	}

	/** Read the opened view again from the outputs kept, and the store pages it had continued. */
	async refresh(cache, depths) {
		const { continued } = this;
		await this.load(this.opened, cache, depths);
		for (const [population, partition] of continued) {
			const cursor = Object.values(this.result.pages[population] ?? {}).find(c => c.partition === partition);
			if (cursor) await this.more(population, cursor);
		}
		this.cache.settle();
		return this.report;
	}

	/** Continue one supplier, retaining the other pages already held. */
	async more(population, cursor) {
		const { result, operator } = this, pages = result?.pages[population] ?? {};
		const key = Object.keys(pages).find(k => valueKey(pages[k]) === valueKey(cursor));
		if (!key) throw new Error("Unknown or expired population cursor");
		if (!Object.hasOwn(cursor, "partition")) {
			const depths = new Map(this.depths), id = PopulationPages.key(population, key);
			depths.set(id, (depths.get(id) ?? 1) + 1);
			return this.refresh(new SessionCache(this.cache.system, this.cache.store), depths);
		}
		const { partition, generation, asOf, after } = pages[key];
		const step = result.steps.find(s => s.step === cursor.step);
		const name = operator.matched(operator.views[result.view])[population][1];
		const entry = step.select.find(item => item.population === name);
		const read = { partition, generation, asOf, select: [{ ...entry, page: { ...entry.page, after } }] };
		const [answer] = await this.cache.answers([read], body => operator.access.storeRead(body));
		if (this.result !== result || pages[key]?.after !== after) throw new Error("Expired population cursor");
		if (!answer.error) this.continued.push([population, partition]);
		else this.cache.forget(read);
		if (!answer.error || answer.status === 410) {
			delete pages[key];
			if (!Object.keys(pages).length) delete result.pages[population];
		}
		operator.addStore(result, this.state, this.outcomes, step, partition.slice(partition.indexOf("/") + 1), read, answer);
		this.report = operator.projectSession(result, this.state, this.outcomes);
		await this.resolveEdits();
		return this.report;
	}

	/** Resolve derived subjects against the same source row that supplied the opened selection.
	 * A missing optional subject (e.g. a first occupation) still has a deterministic handle. */
	async resolveEdits() {
		const { report, operator, cache } = this, { access } = operator;
		const view = operator.views[report.view];
		this.context = view.contextRead ? cache.system.get(valueKey([view.contextRead, report.seed[view.input.name], null]))?.context : undefined;
		this.edits = new Map();
		if (!access.systemUpdate || !view.systemEdits && !view.rootUpdates) return;
		const key = report.seed[view.input.name], source = handleOf(view.input.path, key);
		const selected = new Map(Object.entries(operator.select(report.view, Object.keys(report.fields))).map(([k, v]) => [v, k]));
		for (const [p, route] of Object.entries(view.rootUpdates ?? {})) {
			const s = report.root.handle, field = selected.get(`${view.root}.${unkeyedPath(p)}`);
			if (!field || operator.claimHolder({ s, p }, this.state.instances) !== operator.system) continue;
			const facts = report.facts.filter(f => f.subject === s && f.field === field && elementPath(f.member ?? unkeyedPath(p)) === p);
			if (facts.length <= 1 && facts.every(f => f.writable)) this.edits.set(route, { s, p, was: facts[0]?.value ?? null });
		}
		const rows = new Map();
		const sourceRow = (read, id, handle) => {
			const cacheKey = valueKey([read, id, null]), name = cacheKey + handle;
			if (!rows.has(name)) {
				const row = new Map();
				for (const log of cache.system.get(cacheKey)?.logs ?? []) for (const claim of log.claims)
					if (claim.s === handle && claim.p) row.set(claim.p, row.has(claim.p) ? undefined : claim.v);
				rows.set(name, row);
			}
			return rows.get(name);
		};
		// One route may apply to several selected subjects. Never take a row index or an ID from a submitted claim.
		function* targets() {
			for (const [route, plan] of Object.entries(view.systemEdits ?? {})) {
				const field = selected.get(plan.selection);
				if (!field || access.canUpdate && !access.canUpdate(route, key, report.view)) continue;
				const { linked } = plan;
				if (!linked?.parameter) {
					yield [route, plan, field, linked?.id];
					continue;
				}
				const input = { path: linked.source, attr: "Id" };
				for (const fact of report.facts) {
					if (fact.field !== field || fact.path?.[0]?.from !== report.root.handle) continue;
					const id = access.rootValue(input, fact.subject);
					if (Number.isSafeInteger(id) && id > 0 && (!linked.id || linked.id === id)) yield [route, plan, field, id];
				}
			}
		}
		for (const [route, plan, field, relatedId] of targets()) {
			const keys = { [view.input.name]: key, principal: access.principal };
			if (plan.qualify) {
				if (!this.context || plan.read !== view.contextRead) continue;
				try {
					await operator.qualifications.get(plan)({ view: this.context }, keys, () => ({}));
				} catch { continue; }
			}
			if (plan.absent && (!selected.has(plan.absent) || report.facts.some(f => f.field === selected.get(plan.absent)))) continue;
			// A missing store home for other keys does not invalidate this system-supplied key.
			if (report.gaps.some(gap => gap.field === field && !(gap.reason === "Store.Unhomed" && plan.systemKey) ||
				plan.absent && gap.field === selected.get(plan.absent))) continue;
			const { linked, link } = plan;
			let input = view.input, id = key, readKey = key;
			if (linked) {
				input = { path: linked.source, attr: "Id" };
				id = relatedId;
				if (linked.via) {
					const parent = sourceRow(linked.rootRead, key, source).get(linked.via)?.ref;
					if (!parent) continue;
					readKey = Number(handleKey(parent, operator.reads[plan.read].input.path));
					if (!Number.isSafeInteger(readKey) || readKey <= 0) continue;
				}
			}
			const row = sourceRow(plan.read, readKey, handleOf(input.path, id)), raw = row.get(plan.slot);
			if (!row.size) continue;
			if (linked && (row.get(linked.parent)?.ref !== handleOf(operator.reads[plan.read].input.path, readKey) ||
				row.get("Deleted") === true)) continue;
			if (plan.present?.some(name => row.get(name) == null) || plan.without?.some(name => row.has(name)) ||
				Object.entries(plan.requires ?? {}).some(([name, value]) => row.get(name) !== value)) continue;
			if (row.has(plan.slot) && raw === undefined || plan.when && !conditionHolds(plan.when, path => row.get(path.join(".")))) continue;
			const s = access.rootHandle(input, id, plan.target, plan.scopeName);
			const p = plan.member, component = plan.component;
			if (link) {
				const refs = raw?.set ?? [raw], target = { path: link.source, attr: "Id" };
				const subjects = alias => new Set(report.facts.filter(f => f.population === alias && f.path?.[0]?.from === s && !f.conflict)
					.map(f => f.subject));
				const current = subjects(link.population);
				if (refs.length !== 1 || !refs[0]?.ref || current.size !== 1) continue;
				const [was] = current, old = access.rootValue(target, was);
				if (!old || refs[0].ref !== handleOf(link.source, old) || access.rootHandle(target, old, link.target) !== was) continue;
				if (link.prefix && !report.facts.some(f => f.subject === was && f.field === field && f.value?.startsWith(link.prefix))) continue;
				const choices = link.choices && subjects(link.candidates);
				if (choices && (!choices.has(was) || choices.size < 2 || choices.size !== row.get(link.choices)?.set?.length ||
					!row.get(link.choices).set.every(({ ref }) => {
						const value = Number(handleKey(ref, link.source));
						return Number.isSafeInteger(value) && value > 0 && choices.has(access.rootHandle(target, value, link.target));
					}))) continue;
				this.edits.set(route, { s, p, was, link: { input: target, target: link.target, choices } });
				continue;
			}
			const facts = report.facts.filter(f => f.field === field && f.subject === s && elementPath(f.member ?? unkeyedPath(p)) === p);
			if (plan.membership) {
				const { source, target, ids } = plan.membership, current = keys[ids];
				const handle = id => access.rootHandle({ path: source, attr: "Id" }, id, target);
				const refs = new Set(referenceHandles(raw)), selected = new Set(facts.map(f => f.value?.ref));
				if (!Array.isArray(raw?.set) || raw.set.length !== current.length || selected.size !== current.length ||
					facts.length !== current.length || facts.some(f => f.conflict || f.holder !== operator.system) ||
					current.some(id => !refs.has(handleOf(source, id)) || !selected.has(handle(id)))) continue;
				const was = { set: current.map(id => ({ ref: handle(id) })) };
				this.edits.set(route, { s, p, was, current, handle, membership: plan.membership, choices: [] });
				continue;
			}
			if (facts.length > 1 || facts.some(f => f.conflict || f.holder !== operator.system ||
				s !== report.root.handle && !f.path?.some(hop => hop.from === report.root.handle))) continue;
			const was = component ? raw ?? null : facts[0]?.value ?? null;
			let choices;
			if (plan.sets) choices = plan.allowed.map(value => [value, { set: plan.sets[value] }]);
			if (plan.reference) {
				const { source, target } = plan.reference;
				choices = plan.allowed.map(value => [value, { ref: access.rootHandle({ path: source, attr: "Id" }, Number(value), target) }]);
			}
			const current = choices ? choices.find(([, target]) => jsonEqual(was, target))?.[0] : raw;
			if (choices && (current === undefined || (plan.reference
				? raw?.ref !== handleOf(plan.reference.source, Number(current)) : raw !== current))) continue;
			const reverse = Object.keys(plan.reverse).length ? plan.reverse : null;
			if (reverse && was !== null && (!Object.hasOwn(reverse, was) || reverse[was] !== raw)) continue;
			if (plan.required && was === null) continue;
			if (!component && was === null && raw != null) continue;
			const allowed = plan.allowed;
			if (allowed && !allowed.some(value => value === (current ?? null) || plan.decimal && value != null && raw != null &&
				canonicalNumber(value) === canonicalNumber(raw))) continue;
			if (facts.length && !component) facts[0].writable = true;
			const parameter = linked?.parameter;
			this.edits.set(parameter ? `${route}:${id}` : route, { s, p, was, reverse, allowed, decimal: plan.decimal, ...(component && { component }),
				...(parameter && { route, parameter, current, choices }),
				...(linked && { record: { type: input.path, key: id } }) });
		}
	}

	/** Use the same observed document as the view, including after a session refresh. */
	controls() {
		const { operator, report } = this;
		const keys = operator.access.controlKeys?.(report.view);
		return operator.controls.get(report.view)(this.context, keys && { ...report.seed, ...keys }, this.edits);
	}

	/** Bind one-reference changes to a host selector only when the editor opens. */
	async membershipChoices(route) {
		const edit = this.edits.get(route);
		if (!edit?.membership) return [];
		const options = await this.operator.access.selectChoices(edit.membership.selector);
		if (new Set(options.map(item => item.value)).size !== options.length) throw Error("Duplicate member choice");
		edit.choices = options.map(({ value }) => {
			const id = Number(value);
			if (!Number.isSafeInteger(id) || id <= 0 || String(id) !== value) throw Error("Invalid member identity");
			const ref = edit.handle(id), current = edit.was.set;
			return [value, { set: edit.current.includes(id) ? current.filter(item => item.ref !== ref) : [...current, { ref }] }];
		});
		return options.map(item => ({ ...item, included: edit.current.includes(Number(item.value)) }));
	}

	/** Bind a single submitted control to the session inverse selected when editing began. */
	formClaim(key, observed, form) {
		if (!observed || this.edits.get(key) !== observed) throw Error("Correction observation changed");
		const route = observed.route ?? key, plans = this.operator.bundle.catalogue.correctionForms;
		if (!Object.hasOwn(plans, route) || (route !== key && key !== `${route}:${observed.record?.key}`))
			throw Error("Unknown correction binding");
		const plan = plans[route], value = correctionValue(plan, form, observed);
		if (value === null && plan.required) return { required: true };
		return { value, claim: this.editClaim(observed, value) };
	}

	/** Translate a form's source choice into a target claim, keeping the observation from edit time. */
	editClaim(observed, value) {
		const { s, p, was, component, link, reverse } = observed;
		let v = value;
		if (observed.choices) {
			v = observed.choices.find(([key]) => key === value)?.[1];
			if (v === undefined) throw Error("Unsupported choice");
		} else if (link) {
			if (!Number.isSafeInteger(Number(value)) || Number(value) <= 0 || String(Number(value)) !== value) throw Error("Invalid linked identity");
			v = this.operator.access.rootHandle(link.input, Number(value), link.target);
		} else if (reverse && value !== null) {
			v = Object.keys(reverse).find(key => reverse[key] === value);
			if (v === undefined) throw Error("Unsupported choice");
		}
		return { s, p, was, v, ...(component && { component }) };
	}

	/**
	 * Each handle's home partition and population, from the change set's links and the state's; and for each handle
	 * homed by a link, its parent and the link when a system holds it, which an append must send (spec-08 "Homes").
	 */
	homes(statements, types) {
		const { operator } = this, bundle = operator.store, homes = {};
		for (const [handle, type] of Object.entries(types)) {
			const kind = bundle.kinds.find(item => isA(bundle, type, item.root.type));
			if (kind) homes[handle] = [`${kind.kind}/${handle}`, kind.root.name];
		}
		const claims = [...statements.filter(item => !item.retract).map(item => [item, false]), ...(this.state?.claims ?? []).map(item => [item, true])];
		const via = {}, typed = Object.fromEntries(Object.entries(types).map(([handle, type]) => [handle, { type }]));
		let changed = true;
		while (changed) {
			changed = false;
			for (const [handle, type] of Object.entries(types)) {
				if (Object.hasOwn(homes, handle)) continue;
				search: for (const kind of bundle.kinds) for (const population of kind.populations) {
					if (!isA(bundle, type, population.type)) continue;
					for (const [claim, fromState] of claims) {
						const parent = Session.linkParent(claim, handle, population);
						if (parent === null || !Object.hasOwn(homes, parent) || homes[parent][1] !== population.parent || !homes[parent][0].startsWith(kind.kind + "/")) continue;
						homes[handle] = [homes[parent][0], population.name];
						const held = fromState && operator.claimHolder(claim, typed) !== operator.storeName;
						via[handle] = [parent, held ? pick(claim, ["s", "p", "v", "rel", "roles"]) : null];
						changed = true;
						break search;
					}
				}
			}
		}
		return [homes, via];
	}

	/** The links a system holds that home `subjects`, and their parents up to the anchor, each once. */
	static homeLinks(subjects, via) {
		const links = [], keys = new Set();
		for (const subject of subjects) {
			const seen = new Set();
			for (let handle = subject; Object.hasOwn(via, handle) && !seen.has(handle); handle = via[handle][0]) {
				seen.add(handle);
				const link = via[handle][1];
				if (link !== null && !keys.has(valueKey(link))) {
					keys.add(valueKey(link));
					links.push(link);
				}
			}
		}
		return links;
	}

	/** The parent a claim links `handle` to along `population`'s link, if it states that link. */
	static linkParent(claim, handle, population) {
		const link = population.link;
		if (Object.hasOwn(link, "rel")) {
			const roles = claim.roles ?? {};
			return claim.rel === link.rel && roles[link.memberRole] === handle ? roles[link.parentRole] ?? null : null;
		}
		if (claim.p !== link.slot) return null;
		const targets = referenceHandles(claim.v);
		if (link.on === "member") return claim.s === handle && targets.length ? targets[0] : null;
		return targets.includes(handle) ? claim.s ?? null : null;
	}

	/** An append of statements with the store file's edit source, their slots' versions and the home links. */
	batch(statements, types, links) {
		const { operator } = this, claims = [], retractions = [], expect = [], mentioned = new Set();
		const mentions = item => [item.s, ...Object.values(item.roles ?? {}), ...referenceHandles(item.v)].filter(Boolean);
		statements.forEach((statement, index) => {
			const entry = Object.fromEntries(Object.entries(statement).filter(([key]) => !["version", "was", "retract"].includes(key)));
			if (Object.hasOwn(statement, "version")) expect.push({ ...pick(entry, SLOT_KEYS), version: statement.version });
			(statement.retract ? retractions : claims).push({ ...entry, n: index + 1, src: "e" });
			for (const handle of mentions(entry)) mentioned.add(handle);
		});
		for (const link of links) for (const handle of mentions(link)) mentioned.add(handle);
		const instances = Object.fromEntries([...mentioned].sort().filter(handle => Object.hasOwn(types, handle)).map(handle => [handle, { type: types[handle] }]));
		return { requestId: this.newId(), expect, ...(links.length ? { links } : {}),
			observations: { format: "onto.observations/1", obs: { ontology: operator.targetModel.namespace, scope: operator.scope },
				sources: { e: operator.store.edit }, instances, claims, retractions } };
	}

	/** Append a batch; an append without an answer is retried once with the same request ID (spec-08 "Retries"), and is `uncertain` if that fails too. */
	async append(partition, body) {
		const { access } = this.operator;
		for (let attempt = 0; attempt < 2; attempt++) {
			try {
				await access.storeAppend(partition, body);
				return { result: "applied", partition };
			} catch (error) {
				if (error instanceof StoreError) throw error;
			}
		}
		return { result: "uncertain", partition, requestId: body.requestId };
	}

	/** The slots that moved since a batch was prepared, each with its current version and value (spec-09 "Atomic per partition"). */
	async moved(partition, expect, versions) {
		const moved = versions.filter((current, index) => expect[index].version !== current.version), subjects = new Map();
		for (const slot of moved) {
			const subject = this.operator.subjectOf(slot);
			if (!subjects.has(subject)) subjects.set(subject, new Set());
			subjects.get(subject).add(slot.p || slot.rel || (Object.hasOwn(slot, "facet") ? `[${slot.facet}]` : "exists"));
		}
		const { results: [answer] } = await this.operator.access.storeRead({ reads: [{ partition,
			select: [...subjects].map(([subject, slots]) => ({ s: subject, slots: [...slots].sort() })) }] });
		const values = new Map((answer.observations?.claims ?? []).filter(claim => Object.hasOwn(claim, "v")).map(claim => [slotKey(claim), claim.v]));
		return moved.map(slot => values.has(slotKey(slot)) ? { ...slot, v: values.get(slotKey(slot)) } : slot);
	}

	/**
	 * Send an edit of the opened root to the host's reviewed update for its member (spec-10 "Hosted execution") and read
	 * the record again when it may have changed. Answers `null` when no update is declared for the slot, else its result.
	 */
	async updateRoot(edit) {
		const { operator, report } = this, view = report && operator.views[report.view], update = operator.access.systemUpdate;
		if (!update || !view || typeof edit.p !== "string") return null;
		const found = [...this.edits].filter(([, item]) => item.s === edit.s && item.p === edit.p && item.component === edit.component);
		if (found.length !== 1) return null;
		const [name, { route = name, was, reverse, allowed, decimal, link, record, parameter, choices, membership, current }] = found[0];
		if (!Object.hasOwn(edit, "was") || !Object.hasOwn(edit, "v") ||
			Object.keys(edit).some(k => !["s", "p", "component", "was", "v"].includes(k)) ||
			reverse && edit.v !== null && (typeof edit.v !== "string" || !Object.hasOwn(reverse, edit.v)))
			return { result: "rejected", reason: "operation.change" };
		if (choices ? !jsonEqual(edit.was, was) : edit.was !== was) return { result: "conflict" };
		const wire = value => {
			if (choices) return choices.find(([, target]) => jsonEqual(value, target))?.[0];
			if (link) {
				if (typeof value !== "string" || link.choices && !link.choices.has(value)) return;
				const id = operator.access.rootValue(link.input, value);
				if (Number.isSafeInteger(id) && id > 0 && operator.access.rootHandle(link.input, id, link.target) === value) return String(id);
				return;
			}
			if (decimal && value !== null) return typeof value === "string" && /^\d+(\.\d+)?$/.test(value)
				? allowed.find(item => item !== null && canonicalNumber(item) === canonicalNumber(value)) : undefined;
			return reverse && value !== null ? reverse[value] : value;
		};
		const previous = membership ? current : wire(was), next = wire(edit.v);
		if (previous === undefined || next === undefined || allowed && !allowed.includes(next)) return { result: "rejected", reason: "operation.change" };
		const key = report.seed[view.input.name];
		const result = membership
			? await update(route, key, previous, !current.includes(Number(next)), { [membership.member]: Number(next) })
			: await update(route, key, previous, next, ...(parameter ? [{ [parameter]: record.key }] : []));
		if (WRITTEN.includes(result.result)) await this.notice({ records: [{ type: view.input.path, key }, ...(record ? [record] : [])] });
		return result;
	}

	/**
	 * Route a change set (spec-09 "Changes"): store-held statements to their home partitions, one batch per partition;
	 * a single edit of the opened root may go to its system host (`updateRoot`). After applying, the session reads its view again.
	 */
	async change(changes) {
		const { operator } = this, bundle = operator.store;
		const types = { ...Object.fromEntries(Object.entries(this.state?.instances ?? {}).map(([handle, item]) => [handle, item.type])),
			...Object.fromEntries(Object.entries(changes.instances ?? {}).map(([handle, item]) => [handle, item.type])) };
		const statements = [...(changes.claims ?? []).map(item => ({ ...item })), ...(changes.retractions ?? []).map(item => ({ ...item, retract: true }))];
		const [homes, via] = this.homes(statements, types);
		const results = statements.map(() => ({})), groups = new Map();
		// NOTE: One edit of the opened root may use the host's reviewed update; every other system-held slot is read-only.
		const edited = statements.length === 1 && !changes.instances && await this.updateRoot(statements[0]);
		if (edited) results[0] = edited;
		statements.forEach((statement, index) => {
			if (results[index].result) return;
			const subject = operator.subjectOf(statement), type = types[subject];
			const origin = type ? originOf(bundle, subject, type, operator.scope) : null;
			if (origin === null) results[index] = { result: "rejected", reason: type ? "origin.unknown" : "type" };
			else if (!holds(bundle, origin, type, statement)) results[index] = { result: "readonly" };
			else if (!Object.hasOwn(homes, subject)) results[index] = { result: "unhomed" };
			else {
				const partition = homes[subject][0];
				if (!groups.has(partition)) groups.set(partition, []);
				groups.get(partition).push(index);
			}
		});
		for (const [partition, indexes] of groups) {
			const subjects = [...new Set(indexes.map(index => operator.subjectOf(statements[index])))];
			const body = this.batch(indexes.map(index => statements[index]), types, Session.homeLinks(subjects, via));
			const read = this.report?.calls.find(call => call.partition === partition && call.generation !== undefined);
			if (read) body.generation = read.generation;
			let outcome;
			try {
				outcome = await this.append(partition, body);
			} catch (error) {
				if (!(error instanceof StoreError)) throw error;
				outcome = error.error === "precondition" ? { result: "conflict", partition, moved: await this.moved(partition, body.expect, error.details.versions) }
					: { result: "rejected", partition, reason: error.details.check ?? error.error };
			}
			for (const index of indexes) results[index] = outcome;
		}
		const partitions = [...groups].filter(([, indexes]) => results[indexes[0]].result === "applied").map(([partition]) => partition);
		if (this.opened && partitions.length) await this.notice({ partitions });
		return { statements: statements.map((statement, index) => ({ ...pick(statement, SLOT_KEYS), ...results[index] })) };
	}

	/** Run a direct source change and refresh the cached reads it may have changed. */
	async changeSource(change, { dryRun = false } = {}) {
		const result = await this.operator.changeSource(change, { dryRun });
		if (this.opened && !dryRun) {
			const { type, subject } = change;
			const key = subject?.handle ? handleKey(subject.handle, type) : subject?.key;
			const records = result.operations.filter(op => WRITTEN.includes(op.status))
				.map(op => ({ type, key: op.key ?? key, ...(change.effect === "create" ? { created: true } : {}) }));
			if (records.length) await this.notice({ records });
		}
		return result;
	}
}

/**
 * A host's `KeyQuery` (spec-09 "Key queries"): query the store's index as the server (`request`), keep the keys
 * `keyOf(anchor, read)` gives for the list read named `read` (null for an anchor of another origin), put them in the list read's request where its keys
 * parameter goes, and send it with `send`, a `RequestSend`. Only the list read's answer leaves the host. An include no
 * key matches reads nothing; more keys than the parameter takes fail the query, `ViewRead.KeySetTooLarge`.
 */
export function keyQuery(store, request, send, keyOf) {
	return async (query, context) => {
		const keys = query.keys, found = [];
		let after = null;
		for (;;) {
			const page = await store.indexQuery(request, keys.index, { filter: keys.filter, ...(after ? { after } : {}) });
			for (const row of page.partitions) {
				const key = await keyOf(row.anchor, query.read);
				if (key !== null && key !== undefined) found.push(key);
			}
			if (found.length > keys.limit) throw new ViewReadError(`more than ${keys.limit} keys match the query`, "KeySetTooLarge");
			if (!page.next) break;
			after = page.next;
		}
		if (keys.mode === "include" && !found.length) return { status: 200, data: null, empty: true };
		const sent = structuredClone(query.request);
		let target = sent;
		for (const step of keys.at.slice(0, -1)) target = target[step] ??= {};
		target[keys.at.at(-1)] = found;
		return await send(sent, context);
	};
}

// EOF
