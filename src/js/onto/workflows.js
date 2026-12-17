/** Module: workflows — versioned commands over checked snapshots and optional keyed members. */
import { decode, errors } from "hexa/shapes.js";
import { sourceReader } from "./changes.js";
import { creationCommand } from "./creation.js";
import { writeRequest } from "./requests.js";
import { choiceList, predicate } from "./selection.js";
import { bindOperation, bindStage, choiceArgument, stageValue, transitionReads } from "./transitions.js";
import { decimalText, jsonEqual, valueKey } from "./values.js";
import { checkedProjection, decimalUnits, documentPayload, documentProjection, documentUpdate } from "./writing.js";

const bind = (rules, fn) => Object.fromEntries(Object.entries(rules ?? {}).map(([key, rule]) => [key, fn(rule)]));

/** Select exactly one action against the fresh row, after comparing the displayed state. */
function decision(spec) {
	const choose = bind(spec.choose, predicate), include = predicate(spec.include);
	return before => {
		const row = stageValue(before, spec.row);
		const current = Object.fromEntries(spec.was.map(key => {
			const aliases = spec.aliases[key] ?? {}, value = row[key];
			return [key, Object.hasOwn(aliases, value) ? aliases[value] : value];
		}));
		const fields = include(row) ? [...spec.details, ...spec.extra] : spec.details;
		const details = snapshot => {
			const source = stageValue(snapshot, spec.row);
			return { details: Object.fromEntries(fields.map(key => [key, source[key]])) };
		};
		return { edit({ was, value }) {
			if (!jsonEqual(current, was)) return { result: "conflict" };
			const matches = Object.keys(choose).filter(name => choose[name]({ ...before, value }));
			if (matches.length !== 1) return { blocked: true };
			return { name: matches[0], rejected: details(before), present: (_, saved) => details(saved) };
		} };
	};
}

/** Generate once, only after a positive readiness read for an absent identity. */
function generationForm(spec) {
	return async (before, { read }) => {
		const id = stageValue(before, spec.generate) ?? null;
		const ready = id === null && await read(spec.ready).catch(() => false) === true;
		return { display: { [spec.result]: id, ready }, edit: () => id !== null
			? { result: "unchanged", [spec.result]: id } : ready ? { name: spec.operation } : { blocked: true } };
	};
}

/** Confirm a fresh record and its optional linked details once per local calendar day. */
function confirmationForm(spec) {
	const project = bind(spec.arguments, checkedProjection);
	const calendar = new Intl.DateTimeFormat("sv-SE", { timeZone: spec.zone });
	const fieldsOf = fieldProjection({ binding: spec.fields }).raw, detailsOf = fieldProjection({ binding: spec.details }).raw;
	return before => {
		const record = stageValue(before, spec.confirmation), linked = stageValue(before, spec.linked);
		if (!linked && stageValue(record, spec.requiresLink) != null) return;
		const fields = fieldsOf(record), present = !!linked, shared = linked?.[spec.owner] === record[spec.owner];
		const mode = spec.modes[shared ? 2 : present ? 1 : 0];
		const details = present ? detailsOf(linked) : {};
		const items = Object.entries(spec.labels).filter(([key]) => details[key] != null)
			.map(([key, label]) => ({ label, value: details[key] }));
		const confirmedOn = record[spec.day] ?? null, today = calendar.format(new Date()), confirmedToday = confirmedOn === today;
		const state = { record, linked, fields, shared, present, mode, items, confirmedOn, details };
		const select = key => state[key];
		return { version: bind(spec.version, select),
			display: { ...fields, confirmedOn, confirmedToday, name: spec.name.map(key => record[key]).join(" ").trim(),
				...bind(spec.display, select) },
			edit: () => confirmedToday ? { result: "unchanged" } : {
				name: spec.operation, args: (present ? project.linked : project.unlinked)(state),
				present: ({ day }) => day === today || day === calendar.format(new Date()) ? {} : null,
			} };
	};
}

/** Choose the direction of a reversible transition from the fresh state. */
function toggleForm(spec) {
	const project = choiceArgument(spec);
	return before => {
		const active = stageValue(before, spec.toggle) === spec.active;
		return { display: { [spec.flag]: active }, edit(input) {
			if (input.kind !== (active ? spec.disable : spec.enable)) return { stale: true };
			if (active) return { name: input.kind };
			const args = project(input);
			return args ? { name: input.kind, args } : { invalid: true };
		} };
	};
}

/** Select the declared effects for a fresh view. */
function progression(spec) {
	const when = predicate(spec.when), advance = documentProjection(spec.advance), retain = documentProjection(spec.retain);
	return view => {
		const advances = when(view);
		return { advances, effects: (advances ? advance : retain).project(view) };
	};
}

/** Change one nullable field with a required source list and a conditional stage change. */
function scalarForm(spec) {
	const predict = progression(spec.advance), args = checkedProjection(spec.arguments);
	return before => {
		const value = stageValue(before, spec.scalar) ?? null, { advances, effects } = predict(before.view);
		const available = stageValue(before, spec.requires).length > 0;
		return { display: { [spec.field]: value ?? spec.empty, [spec.flag]: available, advances }, edit(input) {
			if (!available) return { blocked: true };
			if (input[spec.field] === value) return { result: "unchanged" };
			return { name: spec.operation, args: args({ input, effects }) };
		} };
	};
}

/** Materialize only declared assignments, preserving unedited siblings in open documents. */
function documentDraft(binding) {
	const writer = documentUpdate(binding);
	return { project: writer.project, write(edits, base = {}) {
		const result = structuredClone(base);
		writer.apply(result, edits, writer.project(base));
		return result;
	} };
}

/** Bind the edited section and its enclosing replacement to one command. */
function sectionCommand(spec) {
	const envelope = documentDraft(spec.envelope), args = checkedProjection(spec.arguments);
	return { project: envelope.project, prepare(section, source) {
		return { name: spec.operation, args: args({ section, document: envelope.write({ section }, source) }) };
	} };
}

/** Merge only changed fields into a section, retaining an existing choice outside tenant defaults. */
function configuredForm(spec, versionReads) {
	const envelope = sectionCommand(spec);
	const valid = predicate(spec.settings), flags = bind(spec.flags, predicate), fields = fieldProjection(spec);
	const requirements = spec.requirements.map(rule => ({ ...rule, when: predicate(rule.when) }));
	return (before, { settings }) => {
		if (!valid(settings)) return;
		const document = stageValue(before, spec.document), current = envelope.project(document).section, draft = fields.raw(current);
		const allowed = stageValue(settings, spec.configured);
		const choices = spec.options.filter(option => !allowed || allowed.includes(option) || option === draft[spec.field]);
		if (!choices.length) return;
		const state = bind(flags, test => test(document));
		return { version: [versionReads.map(key => before[key]), choices], display: { ...draft, ...state, choices }, edit(input) {
			if (!choices.includes(input[spec.field])) return { invalid: true };
			const edits = Object.fromEntries(Object.keys(draft).filter(key =>
				Object.hasOwn(input, key) && input[key] !== draft[key]).map(key => [key, input[key]]));
			const next = fields.write(edits, current), projected = fields.raw(next);
			if (requirements.some(rule => rule.when({ ...projected, ...state }) && rule.fields.some(key => !projected[key])))
				return { invalid: true };
			if (jsonEqual(next, current)) return { result: "unchanged" };
			return envelope.prepare(next, document);
		} };
	};
}

/** Normalize only declared text arguments before projecting the closed command. */
function formArguments(spec) {
	const project = checkedProjection(spec.arguments);
	return input => {
		const normalized = { ...input };
		for (const key of spec.trim) normalized[key] = input[key]?.trim() ?? null;
		return project(normalized);
	};
}

/** Project the choices once and validate each submitted reference against that same snapshot. */
function selectionForm(spec) {
	const args = formArguments(spec);
	const lists = bind(spec.choices, choiceList), required = spec.required, active = predicate(required.filter);
	return async (before, { keys }) => {
		const members = new Set(stageValue(before, required.rows).filter(active).map(row => stageValue(row, required.key)));
		if (!keys[required.members].every(id => members.has(id))) return;
		const display = {};
		for (const [name, choices] of Object.entries(lists)) {
			display[name] = await choices(keys, null, before);
			if (!display[name].length) return;
		}
		const allowed = bind(display, rows => new Set(rows.map(row => row.id)));
		return { display, edit(input) {
			for (const key of Object.keys(spec.subsets))
				if (new Set(input[key]).size !== input[key].length) return { invalid: true };
			for (const [key, list] of Object.entries(spec.select))
				if (!allowed[list].has(input[key])) return { blocked: true };
			for (const [key, list] of Object.entries(spec.subsets))
				if (input[key].some(id => !allowed[list].has(id))) return { blocked: true };
			return { name: spec.operation, args: args(input) };
		} };
	};
}

/** Dispatch a checked action using one unambiguous choice and its private source values. */
function choiceForm(spec, operations) {
	const args = checkedProjection(spec.arguments);
	const choices = choiceList(spec.choices, { allowRepeated: true }), duplicate = predicate(spec.duplicate);
	return async (before, { keys }) => {
		const rows = await choices(keys, null, before);
		if (!rows.length) return;
		const display = rows.map(row => Object.fromEntries(spec.fields.map(key => [key, row[key]])));
		return { display: { [spec.display]: display }, edit(input) {
			const matches = rows.filter(row => row.id === input[spec.reference]);
			if (matches.length !== 1) return { blocked: true };
			const name = input[spec.dispatch], prior = stageValue(before, operations[name].insert.list);
			if (prior.some(row => duplicate({ input, row }))) return { stale: true };
			return { name, args: args(matches[0]) };
		} };
	};
}

/** Edit a member identified by both variant and source key. Only the selected variant supplies operations. */
function variantForm(spec) {
	const { members, key, fields } = spec, project = bind(spec.arguments, checkedProjection);
	const choices = choiceList(spec.choices), active = predicate(spec.active);
	const variants = bind(spec.variants, variant => ({
		...variant, valid: predicate(variant.valid), ...fieldProjection(variant),
	}));
	const draft = row => Object.fromEntries(fields.map(name => [name,
		name === members ? [...row[name]].sort((a, b) => a - b) : row[name]]));
	return async (before, { keys }) => {
		const options = await choices(keys, null, before), allowed = new Set(options.map(row => row.id));
		const valid = (variant, value) => variant.valid(value) && new Set(value[members]).size === value[members].length &&
			value[members].every(id => allowed.has(id));
		const rows = Object.entries(variants).flatMap(([kind, variant]) =>
			stageValue(before, variant.rows).filter(active).map(row => {
				const value = draft(row);
				return { kind, id: row[key], editable: valid(variant, value), ...value };
			}));
		return { display: { ...spec.display, [members]: options, [spec.list]: rows }, edit({ kind, id, was, value }) {
			const variant = variants[kind];
			if (id === null && (was !== null || !value) || value !== null && !valid(variant, value)) return { invalid: true };
			const current = rows.find(row => row.kind === kind && row.id === id);
			if (id !== null && !current?.editable) return { blocked: true };
			// Conflicts use the exact displayed draft, including decimal spelling.
			if (current && !jsonEqual(was, draft(current))) return { result: "conflict" };
			if (value === null) return { name: variant.actions.delete, args: project.delete(current) };
			const next = variant.write(variant.raw(draft(value))), expected = variant.project(next);
			const matches = row => variant.equal(expected, variant.project(draft(row)));
			if (current && matches(current)) return { result: "unchanged" };
			const action = current ? "update" : "create";
			return { name: variant.actions[action], args: project[action]({ current: current ?? null, value: next }),
				present(result) {
					const saved = result[spec.result];
					return active(saved) && valid(variant, draft(saved)) && matches(saved) ? {} : null;
				} };
		} };
	};
}

/** Insert only after qualifying every assigned member and excluding duplicate drafts. */
function assignedForm(spec, operation) {
	const { assigned, preservePeers } = spec, check = bindStage(assigned.stage), duplicate = predicate(spec.duplicate);
	const project = formArguments(spec);
	return async (before, { keys, readStage }) => {
		const readMembers = () => Promise.all(keys[assigned.ids].map(async id => {
			const snapshot = {};
			await check(snapshot, { ...keys, [assigned.key]: id }, readStage);
			return snapshot[assigned.record];
		}));
		const members = await readMembers();
		const version = [...spec.version.map(path => stageValue(before, path)), members.map(row => stageValue(row, assigned.version))];
		const peers = rows => rows.map(row => {
			const { list, key, except } = preservePeers;
			return { ...row, [list]: (row[list] ?? []).filter(item => stageValue(item, key) !== keys[except]) };
		});
		return { display: {}, version, edit(input) {
			const args = project(input);
			if (stageValue(before, operation.insert.list).some(row => {
				if (!duplicate({ keys, row })) return false;
				const item = stageValue(row, spec.item);
				return Object.keys(args).every(key => jsonEqual(item[key], args[key]));
			})) return { stale: true };
			return { name: spec.operation, args, async present(result) {
				return !preservePeers || jsonEqual(peers(members), peers(await readMembers())) ? result : null;
			} };
		} };
	};
}

/** Compare exactly the displayed fields and derive read-back arguments from eligible edits. */
function draftForm(spec) {
	const args = checkedProjection(spec.arguments);
	const eligible = predicate(spec.eligible), valid = spec.valid && predicate(spec.valid);
	const compact = documentDraft(spec.binding), expanded = spec.extra ? documentDraft(spec.extra.binding) : compact;
	const include = spec.extra && predicate(spec.extra.when), extra = spec.extra?.discriminator;
	const predict = spec.prediction && documentProjection(spec.prediction).project;
	const effects = (spec.effects ?? []).map(rule => ({ when: predicate(rule.when), allow: predicate(rule.allow),
		predict: documentProjection(rule.prediction).project }));
	return before => {
		const row = stageValue(before, spec.row);
		if (!eligible(row)) return;
		const available = include?.(row);
		return { display: (available ? expanded : compact).project(row), edit({ was, value }) {
			const full = extra && Object.hasOwn(was, extra);
			if (extra && (full !== Object.hasOwn(value, extra) || full && !available) || valid && !valid(value))
				return { invalid: true };
			const writer = full ? expanded : compact;
			const fields = writer.write(value, expanded.project(row));
			let prediction = predict ? predict(row) : {};
			for (const rule of effects) {
				if (!rule.when(value)) continue;
				if (!rule.allow(row)) return { blocked: true };
				prediction = rule.predict(value);
			}
			const current = writer.project(row);
			const details = { [spec.result]: current };
			if (!jsonEqual(current, was)) return { result: "conflict", ...details };
			if (jsonEqual(current, value)) return { result: "unchanged", ...details };
			return { name: spec.operation, args: args({ fields, prediction }), rejected: details,
				present: (_, saved) => ({ [spec.result]: writer.project(stageValue(saved, spec.row)) }) };
		} };
	};
}

/** Confirm one generated reference against the eligible targets from the original version. */
function linkForm(spec, versionReads) {
	const members = spec.members, valid = predicate(members.check);
	const links = Object.entries(spec.links).map(([name, rule]) => ({
		...rule, name, filter: predicate(rule.filter), exclude: rule.exclude && predicate(rule.exclude),
	}));
	return async (before, { keys, read }) => {
		const source = stageValue(before, spec.source);
		if (!jsonEqual(source, stageValue(before, spec.mirror))) return;
		const required = new Set();
		const targets = links.map(link => {
			const rows = new Map();
			for (const item of stageValue(before, link.rows)) {
				const row = stageValue(item, link.item);
				if (!link.filter(row) || link.exclude?.(row)) continue;
				rows.set(row[link.key], row);
				if (link.requires) required.add(row[link.requires]);
			}
			return { link, rows };
		});
		if (!targets.some(target => target.rows.size)) return;
		const ids = required.size ? keys[members.ids] : [];
		const related = () => Promise.all(ids.map(id => read(members.read, { [members.key]: id })));
		const records = await related();
		for (const [i, row] of records.entries()) {
			if (!valid({ id: ids[i], row })) return;
			const allowed = new Set(stageValue(row, members.rows).map(item => item[members.field]));
			for (const id of required) if (!allowed.has(id)) return;
		}
		const version = [...versionReads.map(name => before[name]), records];
		return { display: {}, version, edit: () => ({ name: spec.operation, async present(_, saved, last) {
			const next = stageValue(saved, spec.source);
			const selected = targets.filter(({ link }) => next[link.field] !== null);
			if (selected.length !== 1) return null;
			const [{ link, rows }] = selected, target = rows.get(next[link.field]);
			const changed = !jsonEqual(source, next);
			if (!target || !changed && !last || !jsonEqual(records, await related())) return null;
			return { result: changed ? "applied" : "unchanged", target: link.name, date: target[link.date] ?? null };
		} }) };
	};
}

/** Stage-gated dates with an optional full-record command and linked version. */
function dateForm(spec) {
	const { detail, optional, order: [start, end] } = spec;
	const when = predicate(detail.when), required = predicate(detail.required);
	const datesOf = fieldProjection({ binding: spec.dates }).raw;
	const args = checkedProjection(spec.arguments), preparedArgs = checkedProjection(detail.arguments);
	const replacement = binding => {
		const fields = fieldProjection({ binding });
		return row => fields.write(fields.raw(row));
	};
	const header = replacement(detail.fields), item = replacement(detail.items), note = replacement(detail.narrative);
	const datesAt = snapshot => datesOf(stageValue(snapshot, spec.row));
	const version = snapshot => [snapshot.view, snapshot[detail.read] ?? null];
	return async (snapshot, { keys, tests, settings, prepare }) => {
		if (!tests.selected({ keys, row: snapshot.selected })) return;
		const row = stageValue(snapshot, spec.row), stage = row[spec.stage], dates = datesOf(row);
		let prepared = false;
		if (when(row)) {
			try {
				await prepare();
				prepared = true;
			} catch { /* A failed dependent read disables only the detail operation. */ }
		}
		const enabled = stageValue(settings, optional.setting) === true;
		const editable = Object.keys(spec.stages).filter(key => key === optional.field
			? prepared || enabled && spec.stages[key].includes(stage) : spec.stages[key].includes(stage));
		const expectedRequired = prepared && required(row);
		const display = { dates, stage, editable, ...(expectedRequired && { expectedRequired }),
			...(snapshot[detail.read] && !prepared && { unavailable: detail.unavailable }) };
		return { display, version: prepared ? version(snapshot) : [snapshot.view, null],
			refresh: async (after, digest) => ({ dates: datesAt(after), version: await digest(version(after)) }),
			edit(input) {
				const { version, field, value: date } = input;
				if (!editable.includes(field)) return { blocked: true };
				if (field === optional.field) {
					const delta = date && Number(date.slice(0, 4)) - new Date().getUTCFullYear();
					if (date ? delta < optional.years[0] || delta > optional.years[1] : expectedRequired) return { invalid: true };
				}
				if (field === start && dates[end] && date > dates[end] || field === end && dates[start] && date < dates[start])
					return { invalid: true };
				if (dates[field] === date) return { result: "unchanged", dates, version };
				if (!prepared) return { name: field, args: args(input) };
				return { name: detail.operation, args: preparedArgs({ input, header: header(row),
					narrative: note(stageValue(snapshot, detail.note)), items: stageValue(snapshot, detail.rows).map(item) }) };
			} };
	};
}

/** Merge submitted plain text into a mirrored section without re-encoding stored markup. */
function textForm(spec, conversions) {
	const { fields, document } = spec, format = conversions[spec.format], envelope = sectionCommand(spec);
	const { raw: project, write } = fieldProjection(spec);
	return before => {
		const source = before[document], current = project(envelope.project(source).section), exists = stageValue(before, spec.exists);
		if (exists && !jsonEqual(current, project(stageValue(before, spec.mirror)))) return;
		const display = { fields: fields.map(field => ({ ...field, value: current[field.key] })) };
		return { display, edit(input) {
			const patch = Object.fromEntries(Object.entries(input.fields).map(([key, value]) => {
				const text = value?.trim();
				return [key, text ? format(text) : null];
			}));
			const next = write(patch, current);
			if (fields.some(field => field.required && !next[field.key])) return { invalid: true };
			if (exists && jsonEqual(current, next)) return { result: "unchanged" };
			return envelope.prepare(next, source);
		} };
	};
}

/** Replace a generated document with a single file or restore the generated version. */
function replacementForm(spec) {
	const customFile = predicate(spec.custom), generated = predicate(spec.generated);
	const valid = spec.entries && predicate(spec.entries.valid), predict = spec.advance && progression(spec.advance);
	return before => {
		const row = stageValue(before, spec.replacement), custom = customFile(row);
		if (!custom && !generated(row)) return;
		if (valid && !Object.values(stageValue(row, spec.entries.path)).every(valid)) return;
		const { advances: advancesOnUpload, effects } = predict ? predict(before.view) : { advances: false, effects: {} };
		return { display: { custom, advancesOnUpload }, edit({ file }) {
			if (file === undefined) return custom ? { name: "remove" } : { result: "unchanged" };
			if (!(file instanceof File)) return { invalid: true };
			return { name: "upload", args: effects };
		} };
	};
}

/** Named directory entries: deduplicate normalized names and remove only unused, versioned rows. */
function directoryForm(spec, target, conversions) {
	const project = bind(spec.arguments, checkedProjection);
	const visible = predicate(spec.visible), unused = bindStage(spec.unused), normalize = conversions[spec.normalize];
	const { name } = spec;
	return (before, { keys, readStage }) => {
		const rows = stageValue(before, target.rows).filter(row => visible({ keys, row }));
		const entries = rows.map(row => ({ id: stageValue(row, target.key), [name]: row[name], version: valueKey(row) }));
		return { display: { [spec.directory]: entries, ...spec.options }, async edit(input) {
			if (input.kind === "create") {
				const value = normalize(input[name]);
				if (rows.some(row => normalize(row[name]).toLowerCase() === value.toLowerCase())) return { stale: true };
				return { name: input.kind, args: project.create({ input, normalized: value }) };
			}
			const entry = entries.find(row => row.id === input.id);
			if (!entry) return { missing: true };
			if (entry.version !== input.version) return { stale: true };
			const args = project.remove(entry);
			try { await unused({}, { ...keys, ...args }, readStage); }
			catch (error) {
				if (error instanceof Response) throw error;
				return { blocked: true };
			}
			return { name: input.kind, args };
		} };
	};
}

/** Principal-scoped list with whole-row removal and single-field optimistic edits. */
function listForm(spec, target) {
	const project = bind(spec.arguments, checkedProjection);
	const visible = predicate(spec.visible), active = predicate(spec.active), editable = predicate(spec.editable);
	const reader = documentDraft(spec.list), fields = Object.keys(spec.list.paths);
	const { trim, limits, range: [start, end] } = spec.create;
	return (before, { keys }) => {
		const rows = stageValue(before, target.rows), display = rows.filter(row => visible({ keys, row }));
		return { display, edit(input) {
			const { kind, id, fields: draft, field, was, value } = input;
			if (kind && !rows.every(row => active({ keys, row }))) return { blocked: true };
			if (kind === "create") {
				if (draft[end] != null && draft[end] < draft[start] ||
					Object.entries(limits).some(([key, limit]) => draft[key]?.length > limit)) return { invalid: true };
				const args = reader.project(draft);
				for (const key of trim) args[key] = args[key]?.trim() ?? null;
				if (rows.some(row => fields.every(key => row[key] === args[key]))) return { stale: true };
				return { name: kind, args: reader.write(args) };
			}
			const current = display.find(row => stageValue(row, target.key) === id);
			if (kind === "remove") return current && jsonEqual(current, was)
				? { name: kind, args: project.remove(current) } : { stale: true };
			if (!current || !editable(current)) return { blocked: true };
			if (current[field] !== was) return { result: "conflict" };
			if (was === value) return { result: "unchanged" };
			return { name: field, args: project[field]({ row: current, input }) };
		} };
	};
}

/** Diff ordered [link, record] pairs and verify both sides of changed relationships. */
function deltaForm(spec) {
	const args = checkedProjection(spec.arguments);
	const { foreign, index, related, rollup, key } = spec;
	const actions = bind(spec.actions, rule => ({ ...rule, request: checkedProjection(rule.request), confirm: predicate(rule.confirm),
		reverse: rule.reverse && bind(rule.reverse, predicate) }));
	const { project, write } = documentDraft(spec.delta), choices = choiceList(spec.choices);
	const restricted = predicate(spec.restricted), active = predicate(related.active), load = bindStage(related.stage);
	const fixed = Object.entries(spec.fixed);
	return async (snapshot, { keys, readStage }) => {
		const parent = stageValue(snapshot, spec.parent), rows = stageValue(snapshot, spec.choices.rows);
		const locked = restricted(parent), pairs = new Map(rows.map(pair => [pair[0][foreign], pair]));
		const members = (await choices(keys, null, snapshot)).map(({ id, label }) => ({ ...project(pairs.get(id)[0]), label }));
		async function inspect(id) {
			const page = {};
			await load(page, { ...keys, [foreign]: id }, readStage);
			const links = stageValue(page, related.links);
			return { record: stageValue(page, related.record), count: links.filter(row => row.id === parent.id && active(row)).length,
				others: links.filter(row => row.id !== parent.id).map(valueKey).sort() };
		}
		return { display: { [spec.flag]: locked, members }, version: [parent, rows], async edit(input) {
			const chosen = new Map(input.members.map(row => [row[foreign], write(row)]));
			if (chosen.size !== input.members.length) return { invalid: true };
			const changes = new Map(), batches = bind(actions, () => []);
			function change(id, action, source) {
				const rule = actions[action];
				batches[action].push(rule.request(source));
				changes.set(id, { rule, source });
			}
			let next = Math.max(spec.firstIndex - 1, ...rows.map(([link]) => link[index])) + 1;
			for (const [id, row] of chosen) {
				const link = pairs.get(id)?.[0];
				if (locked && fixed.some(([key, initial]) => row[key] !== (link?.[key] ?? initial))) return { invalid: true };
				if (!link) change(id, "create", { member: row, index: next++ });
				else if (!jsonEqual(project(link), row)) change(id, "update", { member: row, link });
			}
			for (const [id, [link]] of pairs) if (!chosen.has(id)) change(id, "remove", { link });
			if (!changes.size) return { result: "unchanged" };
			const ids = [...changes.keys()].filter(id => changes.get(id).rule.reverse);
			const before = new Map(await Promise.all(ids.map(async id => [id, await inspect(id)])));
			for (const [id, row] of before)
				if (!changes.get(id).rule.reverse.before(row)) return { blocked: true };
			let status = parent[rollup.field] ?? null;
			if (locked && chosen.size && !rollup.retain.includes(status)) {
				const values = [...chosen.keys()].map(id => (pairs.get(id)?.[1] ?? before.get(id).record)[rollup.source]);
				const rule = rollup.rules.find(test => test.any ? values.some(v => test.any.includes(v)) : values.every(v => test.all.includes(v)));
				if (rule) status = rule.value;
			}
			return { name: spec.operation, args: args({ batches, status }), async present(_, saved) {
				const result = stageValue(saved, spec.choices.rows);
				if (result.length !== chosen.size) return null;
				const byClient = new Map(result.map(([link]) => [link[foreign], link]));
				for (const [id, { rule, source }] of changes)
					if (!rule.confirm({ source, saved: byClient.get(id) ?? null })) return null;
				for (const [link, record] of result) {
					const old = pairs.get(record.id), wanted = chosen.get(record.id);
					if (!wanted || !jsonEqual(project(link), wanted)) return null;
					if (old) {
						if (!jsonEqual([link, record], [write(wanted, old[0]), old[1]])) return null;
					} else if (record[rollup.source] !== before.get(record.id).record[rollup.source] ||
						rows.some(([prior]) => prior[key] === link[key])) return null;
				}
				const confirmed = await Promise.all(ids.map(inspect));
				return ids.every((id, i) => changes.get(id).rule.reverse.confirm({ before: before.get(id), saved: confirmed[i] })) ? {} : null;
			} };
		} };
	};
}

/** Create for one eligible, unoccupied member and predict conditional parent changes. */
function memberForm(spec) {
	const { membership, occupied, parent, input } = spec;
	const choices = choiceList(spec.choices), active = predicate(membership.filter);
	const when = predicate(parent.when), unless = predicate(parent.unless);
	const entity = documentDraft(parent.binding), args = checkedProjection(spec.arguments);
	return async (before, { keys }) => {
		const members = new Map(stageValue(before, membership.rows).filter(active).map(row => {
			const member = stageValue(row, membership.item);
			return [member.id, member];
		}));
		const allowed = new Set(stageValue(before, membership.allowed));
		const rows = stageValue(before, occupied.rows);
		const taken = new Set(rows.flatMap(row => stageValue(row, occupied.children).map(child => stageValue(child, occupied.key))));
		const available = (await choices(keys, null, before)).filter(({ id }) => members.has(id) && allowed.has(id) && !taken.has(id))
			.map(({ id, label }) => ({ id, name: label }));
		return { display: { [spec.display]: available }, edit(fields) {
			const id = fields[input];
			if (taken.has(id)) return { stale: true };
			if (!available.some(row => row.id === id)) return { invalid: true };
			const context = { parent: stageValue(before, parent.row), member: members.get(id) };
			const expected = when(context) && !unless(context) ? entity.write(parent.set, context.parent) : context.parent;
			return { name: spec.operation, args: args({ member: context.member, count: rows.length + 1, parent: expected }) };
		} };
	};
}

/** Authorize each action from the same collection or member choices shown for it. */
function actionForm({ actions, fields, arguments: projections }, target) {
	const project = bind(projections, checkedProjection);
	return (before, { tests }) => {
		const rows = stageValue(before, target.rows), display = {};
		const choices = bind(actions, rule => {
			const options = rule.all ? (rows.every(tests[rule.all]) ? rule.values : [])
				: rows.filter(tests[rule.filter]).map(row => ({
					id: stageValue(row, target.key), ...bind(fields, path => stageValue(row, path)),
				}));
			display[rule.display] = options;
			return new Set(rule.all ? options : options.map(row => row.id));
		});
		return { display, edit(input) {
			const name = input.kind, field = actions[name].field ?? target.id;
			return choices[name].has(input[field]) ? { name, args: project[name](input) } : { blocked: true };
		} };
	};
}

/** Select an active attachment for removal or bind metadata for a single binary upload. */
function attachmentForm(spec, target) {
	const choices = choiceList(spec.choices), valid = predicate(spec.metadata);
	const { detail } = spec, include = predicate(detail.when);
	const selected = checkedProjection(spec.selection), withDetail = checkedProjection(detail.enabled), plain = checkedProjection(detail.disabled);
	const types = Object.entries(spec.types).map(([value, label]) => ({ value, label }));
	return async (before, { keys }) => {
		const rows = await choices(keys, null, before), enabled = include(before);
		return { display: { [spec.collection]: rows, types, [detail.flag]: enabled }, edit(input, fields) {
			const id = input[target.id];
			if (id != null) return rows.some(row => row.id === id)
				? { name: spec.remove, args: selected(fields) } : { missing: true };
			if (!(input.file instanceof File) || !valid(fields)) return { invalid: true };
			const caption = fields[detail.caption]?.trim() || spec.types[fields.type];
			return { name: spec.upload, args: (enabled ? withDetail : plain)({ type: fields.type, file: fields.file, caption }) };
		} };
	};
}

/** Merge a sparse draft with the fresh record, or qualify a new member of a complete list. */
function recordForm(spec, operation) {
	const { reference, duplicate, verify } = spec, fields = fieldProjection(spec);
	const project = reference && checkedProjection(spec.arguments), predict = verify && checkedProjection(verify.expected);
	const valid = predicate(spec.valid), eligible = spec.eligible && predicate(spec.eligible);
	const choices = reference && choiceList(reference.choices);
	return async (before, { keys }) => {
		const row = spec.current && stageValue(before, spec.current);
		if (eligible && !eligible(row)) return;
		const current = row ? fields.raw(row) : {};
		const display = { ...spec.options, fields: current };
		const candidates = choices && await choices(keys, null, before);
		if (reference) display[reference.display] = candidates.map(({ id, label }) => ({ id, name: label }));
		const version = spec.version?.map(path => stageValue(before, path));
		return { display, version, edit(input) {
			if (spec.remove && input.kind === spec.remove) return { name: spec.remove, args: {} };
			const next = fields.write(input.fields, fields.write(fields.fill(current)));
			if (!valid(next) || Object.entries(spec.retain).some(([field, list]) =>
				next[field] !== current[field] && !spec.options[list].includes(next[field]))) return { invalid: true };
			if (row) return fields.equal(next, current) ? { result: "unchanged" } : { name: spec.operation, args: next };
			const selected = candidates.find(item => item.id === input[reference.input]);
			if (!selected) return { invalid: true };
			const args = project({ fields: next, input, selected, count: stageValue(before, spec.count) + 1 });
			const peers = stageValue(before, operation.insert.list);
			if (peers.some(peer => {
				const other = stageValue(peer, duplicate.item), number = duplicate.number;
				return duplicate.scope.every(key => other[key] === args[key]) &&
					(next[number] !== null ? other[number] === next[number] : fields.equal(fields.fill(other), next));
			})) return { stale: true };
			return { name: spec.operation, args, present(result) {
				const expected = predict({ result, args, keys });
				return verify.rows.every(key => fields.exact(result[key], expected)) ? { [verify.result]: result[verify.result] } : null;
			} };
		} };
	};
}

/** File a versioned creation against its parent and an optional set of selected references. */
function filingForm(spec, conversions) {
	// Repeated candidates remain visible, but a submitted identity must resolve exactly once.
	const filing = spec.filing, choices = spec.choices && choiceList(spec.choices, { allowRepeated: true });
	const parent = checkedProjection(filing.parent), member = filing.member && checkedProjection(filing.member);
	const args = checkedProjection(spec.arguments);
	const derive = bind(spec.derive, ([name, ...fields]) => input => conversions[name](...fields.map(key => input[key])));
	return async (before, { keys }) => {
		const rows = choices && await choices(keys, null, before);
		const display = rows ? { [filing.choices]: rows.map(({ id, label }) => ({ id, name: label })) } : {};
		return { version: stageValue(before, spec.version), display, edit(input) {
			const refs = [parent(keys)];
			if (rows) {
				const ids = input[filing.list];
				if (new Set(ids).size !== ids.length || ids.some(id => rows.filter(row => row.id === id).length !== 1))
					return { invalid: true };
				refs.push(...ids.map(member));
			}
			return { name: spec.operation, args: args({ input, derived: bind(derive, fn => fn(input)), refs }) };
		} };
	};
}

/** Bind a private operation catalogue. The projection supplies display data and converted arguments only. */
export function workflow(plan, project, conversions = {}) {
	const source = sourceReader(plan.sourceBinding, plan.sourceRecords);
	const versionReads = [plan.initial, ...plan.relatedStages ?? []].flatMap(stage => stage.reads);
	const checks = Object.entries(plan.form?.verify ?? {});
	const verifyDetail = checks.length ? (saved, args) => checks.every(([path, [name, key]]) =>
		jsonEqual(conversions[name](stageValue(saved, path)), args[key])) : undefined;
	if (plan.decision) project = decision(plan.decision);
	else if (plan.form?.generate) project = generationForm(plan.form);
	else if (plan.form?.confirmation) project = confirmationForm(plan.form);
	else if (plan.form?.toggle) project = toggleForm(plan.form);
	else if (plan.form?.scalar) project = scalarForm(plan.form);
	else if (plan.form?.configured) project = configuredForm(plan.form, versionReads);
	else if (plan.form?.dates) project = dateForm(plan.form);
	else if (plan.form?.envelope) project = textForm(plan.form, conversions);
	else if (plan.form?.replacement) project = replacementForm(plan.form);
	else if (plan.form?.directory) project = directoryForm(plan.form, plan.target, conversions);
	else if (plan.form?.list && plan.form.create) project = listForm(plan.form, plan.target);
	else if (plan.form?.dispatch) project = choiceForm(plan.form, plan.operations);
	else if (plan.form?.delta) project = deltaForm(plan.form);
	else if (plan.form?.membership) project = memberForm(plan.form);
	else if (plan.form?.actions) project = actionForm(plan.form, plan.target);
	else if (plan.form?.upload) project = attachmentForm(plan.form, plan.target);
	else if (plan.form?.row) project = draftForm(plan.form);
	else if (plan.form?.binding) project = recordForm(plan.form, plan.operations[plan.form.operation]);
	else if (plan.form?.count) {
		const { operation, count } = plan.form, { list } = plan.operations[operation].insert;
		project = before => ({ display: { [count]: stageValue(before, list).length }, edit: () => ({ name: operation }) });
	}
	else if (plan.form?.filing) project = filingForm(plan.form, conversions);
	else if (plan.form?.links) project = linkForm(plan.form, versionReads);
	else if (plan.form?.assigned) project = assignedForm(plan.form, plan.operations[plan.form.operation]);
	else if (plan.form) project = plan.form.variants ? variantForm(plan.form) : selectionForm(plan.form);
	if (!project) throw Error("Missing workflow projection");
	const initial = bindStage(plan.initial), prepare = plan.prepare && bindStage(plan.prepare);
	const stages = (plan.relatedStages ?? []).map(bindStage);
	const tests = bind(plan.tests, predicate), each = bind(plan.each, predicate);
	const operations = new Map(Object.entries(plan.operations).map(([key, op]) =>
		[key, { op, run: op.effect === "create" ? creationCommand(op, {}, verifyDetail) : bindOperation(op),
			dispatch: checkedProjection(op.dispatch), check: op.prepare && bindStage(op.prepare) }]));
	const shape = decode(plan.input);
	const implicit = plan.target?.implicit && predicate(plan.target.implicit);
	const eligible = plan.target?.eligible && predicate(plan.target.eligible);
	function select(snapshot, keys, target = plan.target) {
		if (!target) return;
		const id = keys[target.id];
		if (id == null && !(target === plan.target && implicit?.(snapshot))) return;
		const rows = stageValue(snapshot, target.rows).filter(row => (id == null || stageValue(row, target.key) === id) &&
			(target !== plan.target || !eligible || eligible(row)));
		if (id == null && rows.length !== 1) return;
		if (rows.length > 1) throw Error("Ambiguous workflow member");
		snapshot.selected = rows[0] ?? null;
	}
	const versioned = plan.versioned !== false;
	const versionKey = plan.versionKey ?? "version", writeCheck = plan.writeCheck && bindStage(plan.writeCheck);
	return { limit: plan.limit, multipart: !!plan.multipart, settings: !!plan.settings, route: plan.route,
		company: plan.company !== false, postOnly: !!plan.postOnly,
		async prepare(input, keys, readJson, digest, settings, readBytes) {
			const read = transitionReads({ reads: plan.reads, projectReads: plan.projectReads }, readJson);
			async function load(args) {
				const snapshot = {};
				await initial(snapshot, args, read);
				if (source) await source(snapshot[plan.sourceRead]);
				if (input !== null && writeCheck) await writeCheck(snapshot, args, read);
				for (const stage of stages) await stage(snapshot, args, read);
				for (const [path, valid] of Object.entries(each))
					if (!stageValue(snapshot, path).every(row => valid({ keys: args, row }))) throw Error("Invalid linked row");
				select(snapshot, args);
				return snapshot;
			}
			const before = await load(keys);
			const context = { plan, keys, tests, settings, readStage: read, read: async (name, args) => (await read([name], { ...args, ...keys }))[name],
				prepare: prepare && (() => prepare(before, keys, read)) };
			const options = await project(before, context);
			if (!options) return { blocked: true };
			if (options.missing) return { missing: true };
			const versionOf = snapshot => {
				const values = versionReads.map(key => snapshot[key]);
				return digest(values.length === 1 ? values[0] : values);
			};
			const version = versioned ? await (options.version ? digest(options.version) : versionOf(before)) : undefined;
			if (input === null) return { display: versioned ? { ...options.display, [versionKey]: version } : options.display };
			// Hexa validates JSON metadata. Keep the original binary part for the single send.
			const fields = plan.multipart && input.file instanceof File
				? { ...input, file: { name: input.file.name, size: input.file.size } } : input;
			if (errors(fields, shape).length) return { invalid: true };
			if (versioned && input[versionKey] !== version) return plan.conflict ? { result: "conflict" } : { stale: true };
			const edit = await options.edit(input, fields);
			if (!edit.name) return edit;
			const { op, run, check, dispatch } = operations.get(edit.name);
			const args = dispatch({ edit: edit.args ?? {}, keys, before });
			select(before, args, op.target);
			if (check) {
				try {
					if (op.prepare.forEach) {
						const [[list, key]] = Object.entries(op.prepare.forEach);
						await Promise.all(args[list].map(id => check({}, { ...args, [key]: id }, read)));
					} else await check(before, args, read);
				}
				catch (error) {
					if (error instanceof Response) throw error;
					if (op.prepare.forbidden) return { forbidden: true };
					return op.prepare.blocked ? { blocked: true } : { stale: true };
				}
			}
			if (op.effect === "create") return run.prepare(args, args, readJson);
			let saved;
			const change = run(before, args, input.file, async (names, values) => {
				if (names) return read(names, values);
				saved = await load({ ...values });
				if (op.target) select(saved, values, op.target);
				if (op.preserve.includes("full")) Object.assign(saved, await read(["full"], values));
				return saved;
			}, (name, values) => readBytes(writeRequest(plan.reads[name], values)));
			return { request: change.request, identity: !!(op.insert?.replyPath || op.identity),
				async reconcile(status, reply) {
					if (status >= 400 && status < 500) return { result: status === 409 && (plan.conflict || op.conflict) ? "conflict" : "rejected",
						...edit.rejected };
					const identities = { success: status >= 200 && status < 300 };
					if (op.requireId && !(Number.isSafeInteger(reply) && reply > 0)) return { result: "uncertain" };
					const reported = op.reportKey ? { [op.reportKey]: op.requireId ? reply : args[op.reportKey] } : {};
					if (op.identity && Number.isSafeInteger(reply) && reply > 0) identities[op.identity] = reply;
					// A source can publish a derived link asynchronously. Only confirmation reads may repeat.
					let result;
					for (const delay of op.delays ?? [0]) {
						if (delay) await new Promise(resolve => setTimeout(resolve, delay));
						result = await change.confirm(reply, identities)
							.then(value => value && edit.present ? edit.present(value, saved, delay === op.delays?.at(-1)) : value)
							.catch(() => null);
						if (result) break;
					}
					if (!result) return { result: "unconfirmed", ...reported, ...(op.reportIdentity && identities[op.identity] &&
						{ [op.identity]: identities[op.identity] }) };
					return { result: "applied", ...reported, ...result, ...(op.refresh && await options.refresh(saved, digest)) };
				} };
		} };
}

/** Keep wire spellings in the draft. Normalize only the declared comparison fields. */
function fieldProjection({ binding, decimals }) {
	const reader = documentDraft(binding), keys = Object.keys(binding.paths);
	const fill = row => Object.fromEntries(keys.map(key => [key, row[key] ?? null]));
	const raw = row => fill(reader.project(row));
	function project(row) {
		const fields = raw(row);
		for (const key of decimals) if (typeof fields[key] === "number") fields[key] = String(fields[key]);
		return fields;
	}
	function comparable(row, exact = false) {
		const fields = exact ? { ...row } : fill(row);
		for (const key of decimals) fields[key] = fields[key] == null ? null : decimalText(fields[key]);
		return fields;
	}
	return { fill, raw, project, write: reader.write, equal: (a, b) => jsonEqual(comparable(a), comparable(b)),
		exact: (a, b) => jsonEqual(comparable(a, true), comparable(b, true)) };
}

/** Calendar-month offset with end-of-month clamping, independent of local time. */
function calendarOffset(row, { date, months }) {
	if (row[date] == null || row[months] == null) return null;
	const [year, month, day] = row[date].split("-").map(Number);
	const end = new Date(0);
	end.setUTCFullYear(year, month + row[months], 0);
	if (!Number.isFinite(end.getTime())) return null;
	end.setUTCDate(Math.min(day, end.getUTCDate()));
	return end.toISOString().split("T")[0];
}

/** Share a checked, ordered child replacement across parent creation and versioned edits. */
export function orderedCommands(plan, conversions) {
	const spec = plan.ordered, { record, list, key, index, sum, calendar, select, create } = spec;
	const header = fieldProjection(spec.fields), items = fieldProjection(spec.items), wire = documentUpdate(spec.wire.binding);
	const present = predicate(spec.present), absent = predicate(spec.absent), each = predicate(spec.each);
	const assign = predicate(create.when), exempt = predicate(sum.unless), valid = predicate(spec.saved);
	const active = predicate(select.active), insert = predicate(select.create), replace = predicate(select.update);
	const args = bind(spec.arguments, checkedProjection);
	const draft = checkedProjection(spec.draft), position = documentPayload(spec.position);
	const units = value => decimalUnits(value, sum.scale);
	function prepare(input, creating) {
		const fields = header.write(header.fill(input.fields), creating ? input.fields : {}), rows = input.rows.map(items.fill);
		if (creating) {
			for (const row of [fields, ...rows]) for (const name of Object.keys(row)) row[name] = conversions[create.convert](row[name]);
			for (const [name, value] of Object.entries(create.defaults)) fields[name] ??= value;
			if (assign(fields)) Object.assign(fields, create.assign);
		}
		if (!present(fields) && !absent({ fields, rows }) || !rows.every(each)) return;
		if (!exempt(fields) && rows.reduce((total, row) => total + units(row[sum.field]), 0n) !== units(fields[sum.total])) return;
		return { fields, rows, wire: rows.map((row, i) => {
			const result = position({ row: {}, value: i });
			wire.apply(result, row);
			return result;
		}) };
	}
	function project(row, owner, expected) {
		if (!valid({ row, owner })) return null;
		const ordered = [...row[list]].sort((a, b) => a[index] - b[index]);
		if (new Set(ordered.map(item => item[key])).size !== ordered.length || ordered.some((item, i) => item[index] !== i)) return null;
		const fields = header.project(row[record]), rows = ordered.map(items.project);
		if (expected && (!header.equal(fields, expected.fields) || rows.length !== expected.rows.length ||
			rows.some((item, i) => !items.equal(item, expected.rows[i]) ||
				(ordered[i][calendar.result] ?? null) !== calendarOffset(expected.rows[i], calendar)))) return null;
		return { id: row[record][key], fields, rows };
	}
	const command = creationCommand(plan.create, conversions, (saved, input) => {
		const parent = stageValue(saved, create.parent), rows = parent[create.list];
		return present(input.fields) ? rows.length === 1 && !!project(rows[0], stageValue(parent, create.owner), input) : !rows.length;
	});
	const editor = workflow(plan.editor, snapshot => {
		const parent = snapshot.selected;
		if (!Array.isArray(parent?.[select.list])) return { missing: true };
		const owner = stageValue(parent, plan.editor.target.key);
		const available = parent[select.list].filter(row => active(row[record]) && row[record][select.owner] === owner);
		const byId = new Map(available.map(row => [row[record][key], row]));
		if (byId.size !== available.length) return;
		const [first] = available.sort((a, b) => String(b[record][select.latest]).localeCompare(String(a[record][select.latest])) ||
			b[record][key] - a[record][key]);
		const latest = first ? project(first, owner) : null;
		if (first && !latest) return;
		const canCreate = insert(parent), canEdit = replace(parent);
		const display = bind(select.display, path => stageValue(snapshot, path)?.toString() ?? null);
		return { display: { ...display, canCreate, canEdit, latest }, edit(input) {
			const id = input[select.id], current = byId.get(id);
			if (id === null ? !canCreate : !canEdit || !current || !project(current, owner)) return { blocked: true };
			const edit = prepare(input, false);
			if (!edit) return { invalid: true };
			if (current && project(current, owner, edit)) return { result: "unchanged" };
			const name = current ? "update" : "create";
			return { name, args: args[name]({ parent, current: current ?? null, input, fields: edit.fields, wire: edit.wire }),
				present(result) {
					const saved = project(result[select.result], owner, edit);
					return saved && { [select.result]: saved };
				} };
		} };
	});
	return { editor, create: { ...command, async prepare(input, keys, read) {
		const edit = prepare(input, true);
		if (!edit) return { invalid: true };
		return command.prepare(draft({ input, edit }),
			args.loan({ keys, fields: edit.fields, wire: edit.wire }), read);
	} } };
}

// EOF
