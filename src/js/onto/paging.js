/**
 * Module: paging — what a session keeps between reads, and the pages of the populations a system supplies (spec-09
 * "State", "Population pages"), as `integrations/hexa/paging.py`.
 */

import { sourceState } from "./observations.js";
import { requestFor } from "./requests.js";
import { referenceHandles, valueKey } from "./values.js";

// -----------------------------------------------------------------------------
//
// OPERATIONS
//
// -----------------------------------------------------------------------------

/**
 * The outputs of a session's reads, by request: a system read's step, value and page; a store read's selection.
 *
 * A refresh starts a new cache from the outputs its notice left valid. A request repeated takes its answer from them,
 * and what failed is asked for again; a store's 404 is an answer.
 */
export class SessionCache {
	constructor(system = [], store = []) {
		this.system = new Map();
		this.store = new Map();
		this.earlierSystem = new Map([...system].filter(([, output]) => output.status === "ok"));
		this.earlierStore = new Map([...store].filter(([, answer]) => !Object.hasOwn(answer, "error") || answer.status === 404));
	}

	/** The output an earlier run left for a system read. */
	recall(key) {
		return this.earlierSystem.get(key);
	}

	keep(key, output) {
		this.system.set(key, output);
	}

	/** The store's answers to `reads`, in order, asking in one batch for those not held. */
	async answers(reads, storeRead) {
		const keys = reads.map(read => valueKey(read));
		for (const key of keys) if (this.earlierStore.has(key)) this.store.set(key, this.earlierStore.get(key));
		const missing = reads.filter((_, index) => !this.store.has(keys[index]));
		if (missing.length) {
			const { results } = await storeRead({ reads: missing });
			missing.forEach((read, index) => this.store.set(valueKey(read), results[index]));
		}
		return keys.map(key => this.store.get(key));
	}

	forget(read) {
		this.store.delete(valueKey(read));
	}

	/** End a refresh: what it did not use again is dropped. */
	settle() {
		this.earlierSystem = new Map();
		this.earlierStore = new Map();
	}
}

/**
 * The pages one run of a view holds of the populations its system supplies: the first, or as many as `depths` says by
 * population and step. A read with page parameters is requested page by page; another is read whole and cut.
 */
export class PopulationPages {
	/** The key of a population's supplier in `depths`. */
	static key(alias, name) {
		return valueKey([alias, name]);
	}

	constructor(operator, rooted, planned, depths = new Map()) {
		Object.assign(this, { operator, rooted, depths, cursors: {} });
		// NOTE: A read's page sizes, by the paged populations it supplies, through the hops that supply them.
		this.sizes = new Map();
		this.requests = new Map();
		for (const path of Object.values(planned.paths)) {
			rooted.paths[path.objectPopulation ?? path.population].forEach((hop, index) => {
				const name = path.hops[index].supplier, alias = hop.population;
				if (!name || !rooted.pages?.[alias] || hop.test !== undefined) return;
				if (!this.sizes.has(name)) this.sizes.set(name, new Map());
				this.sizes.get(name).set(alias, rooted.pages[alias]);
			});
		}
		for (const { step } of planned.steps) if (this.isRequested(step)) this.requests.set(step, this.pageRequests(step));
	}

	/** Whether the system pages a record read itself, through the read's page parameters. */
	isRequested(name) {
		return Boolean(this.operator.reads[name].parameters);
	}

	depth(alias, name) {
		return this.depths.get(PopulationPages.key(alias, name)) ?? 1;
	}

	/** The page parameters of each page held of a read that declares them. */
	pageRequests(name) {
		const sizes = this.sizes.get(name), parameters = Object.entries(this.operator.reads[name].parameters);
		if (sizes?.size !== 1) throw new Error(`${name}: a paged request must supply one paged population`);
		const [[alias, hint]] = sizes, size = Math.min(hint, parameters.find(([, item]) => item.part === "size")[1].max ?? hint);
		sizes.set(alias, size);
		return Array.from({ length: this.depth(alias, name) }, (_, index) =>
			Object.fromEntries(parameters.map(([key, item]) => [key, item.part === "number" ? item.first + index : size])));
	}

	/** Give the plan's first paged reads their first page's request. */
	describe(planned) {
		for (const step of planned.steps) {
			const pages = this.requests.get(step.step);
			if (pages && !step.requires.length) Object.assign(step, requestFor(this.operator.reads[step.step], planned.seed[this.rooted.input.name], pages[0]));
		}
	}

	/** The part of a read's output its pages hold, before its keys are followed; notes a cursor where more remains. */
	output(name, output, index) {
		if (output.status !== "ok") return output;
		for (const [alias, size] of this.sizes.get(name) ?? []) {
			const rows = this.rows(alias, output.logs), depth = this.depth(alias, name), end = depth * size;
			let more;
			if (this.isRequested(name)) {
				if (rows.length > size) throw new Error(`${name}: response exceeds requested page size`);
				more = index % depth === depth - 1 && rows.length === size;
			} else {
				more = rows.length > end;
				if (more) output = this.cut(name, output, new Set(rows.slice(end)));
			}
			if (more) (this.cursors[alias] ??= {})[name] = { step: name, after: end };
		}
		return output;
	}

	/** The source instances of a population in a read's logs, in the read's order. */
	rows(alias, logs) {
		const { bundle, targetModel } = this.operator, { type } = this.rooted.populations[alias];
		const sources = new Set(bundle.mapping.plans.filter(plan => targetModel.isA(plan.target, type)).map(plan => plan.source));
		return [...new Set(logs.flatMap(log => log.claims.filter(claim => claim.s && sources.has(log.instances[claim.s].type)).map(claim => claim.s)))];
	}

	/** A whole response without its `hidden` rows, and with only the keys the others discover. */
	cut(name, output, hidden) {
		const { operator } = this, { provides } = operator.reads[name];
		const logs = output.logs.map(log => ({ ...log, instances: Object.fromEntries(Object.entries(log.instances).filter(([handle]) => !hidden.has(handle))),
			claims: withoutHandles(log.claims, hidden), retractions: withoutHandles(log.retractions ?? [], hidden) }));
		if (!provides) return { ...output, logs };
		const state = sourceState(operator.sourceModel, logs);
		return { ...output, logs, discovered: operator.access.discover ? [...operator.access.discover(state, provides)] : operator.discoverKeys(state, provides) };
	}
}

/** The claims that do not mention `hidden` instances; a collection loses those members and becomes partial. */
function withoutHandles(claims, hidden) {
	return claims.flatMap(claim => {
		if ([claim.s, claim.ctx, ...Object.values(claim.roles ?? {})].some(handle => hidden.has(handle))) return [];
		if (!referenceHandles(claim.v).some(handle => hidden.has(handle))) return [claim];
		if (!Array.isArray(claim.v.set)) return [];
		return [{ ...claim, v: { set: claim.v.set.filter(item => !hidden.has(item?.ref)), partial: true } }];
	});
}

// EOF
