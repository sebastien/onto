/** Module: collections — edit a selected row and reconcile the full replacement and its memberships. */
import { decode, errors, slot } from "hexa/shapes.js";
import { collectionOperations, relatedRows, sourceReader } from "./changes.js";
import { responseValue } from "./requests.js";
import { choiceList, predicate } from "./selection.js";
import { bindOperation, bindStage } from "./transitions.js";
import { canonicalNumber, jsonEqual } from "./values.js";
import { assignedId, checkedProjection, documentPayload, documentUpdate, linkedProjection, replacementDocument, withDefaults } from "./writing.js";

function documentReader(plan, guard) {
	for (const [name, entry] of Object.entries(plan.slots ?? {})) slot(name, decode(entry.shape));
	const read = plan.read && decode(plan.read), qualify = bindStage(guard);
	const sources = [sourceReader(plan.sourceBinding, plan.sourceRecords),
		sourceReader(plan.positionBinding, plan.positionRecords)].filter(Boolean);
	return async (host, keys) => {
		const view = await host.readSection(plan.section);
		if (read && errors(view, read).length) throw Error("Invalid document snapshot");
		await qualify({ view }, { ...keys }, () => ({}));
		for (const check of sources) await check(view);
		return view;
	};
}

/** Project replacement groups and check both the saved document and its shared fields. */
export function replacementEditor(plan) {
	const { replacement, peer } = plan, { key, document, ownerKey } = replacement;
	const read = documentReader(plan, replacement.guard), edit = decode(plan.edit);
	const related = peer && documentReader(peer, peer.guard);
	const choices = Object.entries(replacement.choices).map(([name, spec]) => [name, choiceList(spec)]);
	const groups = {};
	for (const [name, spec] of Object.entries(plan.groups)) {
		const writer = documentUpdate(spec.operation), fields = Object.keys(spec.operation.paths);
		groups[name] = { ...spec, writer, available: spec.available && bindStage(spec.available),
			project(row) {
				const source = writer.project(row);
				return { id: spec.root ? null : row[key], fields: Object.fromEntries(fields.map(k => [k, source[k] ?? null])) };
			} };
	}
	const operation = replacementDocument(replacement, groups);
	const versionOf = revisionOf(plan.revision);
	return async (host, keys) => {
		const owner = keys[ownerKey];
		async function load() {
			const view = await read(host, keys);
			if (!operation.valid(view[document], owner)) throw Error("Invalid replacement document");
			return view;
		}
		const before = await load(), data = before[document], external = {};
		for (const [name, choose] of choices) external[name] = await choose(keys, host.readJson, before);
		const display = { ...external };
		for (const [name, group] of Object.entries(groups)) {
			if (group.available) {
				try { await group.available({ view: before }, { ...keys }, () => ({})); }
				catch { continue; }
			}
			display[name] = group.root ? group.project(data) : data[name].map(row => group.item
				? { [group.member]: row[group.member], ...group.project(row[group.item]) } : group.project(row));
		}
		return { multipart: false, display, version: versionOf(before),
			async prepare(input, version) {
				if (errors(input, edit).length) return null;
				if (input.version !== version) return { stale: true };
				const group = groups[input.collection];
				if (!Object.hasOwn(display, input.collection) || group.item && input.id == null)
					return { blocked: "unprepared", message: group.blocked };
				const change = operation.plan(data, owner, input, external);
				if (change.error) return { error: change.error };
				if (change.missing) return { missing: true };
				if (!change.payload) return { unchanged: true };
				const prior = related && (await related(host, keys))[document];
				if (!operation.consistent(data, prior))
					throw Error("Divergent shared fields");
				return { version, request: host.save(change.payload), requiresReply: false, async confirm() {
					const [after, linked] = await Promise.all([load(), related && related(host, keys)]);
					return host.preserved(before, after) && operation.confirm(change, after[document], prior, linked?.[document]);
				} };
			} };
	};
}

function fieldsOf(spec) {
	const writer = documentUpdate(spec.operation), fields = Object.keys(spec.operation.paths);
	return { ...writer, project(row) {
		const source = writer.project(row);
		if (spec.optional && fields.some(key => !spec.optional.includes(key) && source[key] === undefined))
			throw Error("Incomplete document projection");
		return Object.fromEntries(fields.map(key => [key, source[key] ?? null]));
	} };
}

/** Bind the digest to the ordered observations used to display the document. */
function revisionOf({ project, defaults }) {
	const version = checkedProjection(project);
	return (view, peer, settings) => {
		const source = { view, peer, settings };
		return version(defaults.length ? withDefaults(source, defaults) : source).parts;
	};
}

/** Validate the merged draft, distinguishing omitted edits from cleared and changed fields. */
function editChecks(rules = []) {
	const checks = rules.map(rule => ({ when: predicate(rule.when), require: predicate(rule.require), message: rule.message }));
	return (data, current, changes, fields) => {
		if (!checks.length) return;
		const changed = Object.fromEntries(Object.entries(changes).filter(([key, value]) => !jsonEqual(value, current[key])));
		const draft = { data, current, changes, changed, fields };
		return checks.find(rule => rule.when(draft) && !rule.require(draft))?.message;
	};
}

/** A source list of reviewed choices plus at most one free-text value. */
function splitChoices(spec) {
	const { wire, selected, other, choices, reserved, invalid, empty } = spec;
	const read = checkedProjection(spec.read), display = checkedProjection(spec.display);
	const input = checkedProjection(spec.input), write = checkedProjection(spec.write);
	const allowed = new Set(choices);
	return {
		project(fields) {
			const { values } = read(fields);
			values.selected.sort();
			delete fields[wire];
			Object.assign(fields, display(values));
		},
		compose(edits, next) {
			const { selected: values, other: raw } = input(next), text = raw?.trim();
			if (new Set(values).size !== values.length || raw !== null &&
				(!text || text.toLowerCase() === reserved || allowed.has(text))) return invalid;
			if (!values.length && !text) return empty;
			delete edits[selected];
			delete edits[other];
			Object.assign(edits, write({ values: { selected: values, other: text ?? null } }));
		},
	};
}

/** Verify linked records and the surrounding section independently of the wire payload. */
function profilePreservation(plan, spec, conversions) {
	const project = documentPayload(plan.preservation), saved = predicate(plan.savedProfiles);
	const predict = linkedProjection(spec, conversions), bind = checkedProjection(plan.profileRow);
	const rows = plan.keyed?.linked.rows ?? plan.collection.owners;
	return (host, before, data, fields, input) => {
		let watched, matched = false;
		const records = [];
		for (const original of before[rows]) {
			if (spec.selected && original[spec.key] !== input[spec.foreignKey]) {
				records.push(original);
				continue;
			}
			if (spec.selected && matched) throw Error("Ambiguous linked document");
			matched = true;
			let result;
			try { result = predict(data, original, fields); }
			catch (error) {
				if (spec.selected) throw error;
				return { conflict: true };
			}
			if (result.invalid && spec.selected) throw Error("Invalid linked document");
			if (!result.row) return result;
			const source = { original, predicted: result.row };
			if (spec.selected) source.input = input;
			records.push(bind(source).record);
			if (result.watched) watched = result.watched;
		}
		if (spec.selected && !matched) throw Error("Missing linked document");
		const expected = project({ before, records });
		return { watched, preserved: after => saved({ records, after }) && host.preserved(expected, after) };
	};
}

/** Bind visible fields and allowed selections to the same fresh configuration. */
function configuredFields(plan) {
	const settingsShape = decode(plan.settings);
	const groups = plan.categories.map(group => ({ ...group, when: predicate(group.when), read: predicate(group.read),
		require: predicate(group.require), choices: group.choices.map(choice => ({ ...choice,
			unless: choice.unless && predicate(choice.unless) })) }));
	return (view, settings, projected) => {
		if (errors(settings, settingsShape).length) throw Error("Invalid configuration");
		const fields = {}, sections = [], checks = [];
		for (const group of groups) {
			if (!group.when(view)) continue;
			if (!group.read(view)) throw Error("Incomplete option group");
			const section = { ...group.display };
			for (const key of group.fields) fields[key] = projected[key];
			for (const choice of group.choices) {
				const { field, available, multiple, setting, requiredUnless } = choice;
				const configured = setting && responseValue(settings, setting);
				const allowed = available && new Set(responseValue(view, available.rows).map(row => row[available.key]));
				const current = multiple ? fields[field] : [fields[field]];
				const values = [...new Set([...(configured ?? choice.values), ...(multiple ? current : [])])].filter(value =>
					current.includes(value) || ((!allowed || allowed.has(value)) && (choice.unless?.(view) ||
						!choice.excludeSuffix?.some(suffix => value.endsWith(suffix)))));
				section[choice.display] = values;
				checks.push(next => {
					const selected = multiple ? next[field] : [next[field]];
					if (!Array.isArray(selected) || new Set(selected).size !== selected.length || selected.some(v => !values.includes(v)) ||
						!selected.length && requiredUnless && Object.entries(requiredUnless).some(([key, value]) => next[key] !== value))
						return choice.error;
				});
			}
			const { field, display, options, value } = group.optional;
			section[display] = section[options].includes(value) || projected[field] != null;
			if (section[display]) fields[field] = projected[field];
			sections.push(section);
			checks.push(next => !group.require(next) && group.error);
		}
		for (const [key, flag] of Object.entries(plan.form.optional)) {
			if (projected[key] != null && typeof projected[key] !== "string") throw Error("Invalid optional text");
			if (projected[key] != null || responseValue(settings, flag) === true) fields[key] = projected[key];
		}
		return { display: { fields, [plan.form.output]: sections }, validate(next) {
			for (const check of checks) {
				const message = check(next);
				if (message) return message;
			}
		} };
	};
}

/** Project named owners, nested editable lists or membership destinations. */
function listDisplay(plan, before, peer, project, collection, actions) {
	const { document, labels, groups } = plan.form, data = before[document];
	const names = new Map(before[labels.rows].map(row => [row[labels.key], labels.name.map(key => row[key]).filter(Boolean).join(" ")]));
	if (!groups) {
		const { owner, key, list } = plan.collection;
		return { [labels.list]: [...names].map(([id, name]) => ({ id, label: name || labels.fallback + id })),
			[plan.display]: data[list].map(row => ({ id: row[key], [owner]: row[owner], fields: project(row) })) };
	}
	const rows = (peer ?? before)[document][groups.list];
	const display = { [groups.list]: rows.map((row, index) => {
		const id = responseValue(row, groups.key), links = row[groups.links];
		if (actions) return { id, number: index + 1, removable: rows.length > plan.actions.operations.remove.minimum && actions.empty(row),
			[groups.members]: links.map(link => ({ id: link.id, name: names.get(link[groups.member]) || labels.fallback + link[groups.member] })) };
		const title = groups.prefix + (index + 1), members = links.map(link => names.get(Number(link[groups.member]))).filter(Boolean).join(", ");
		if (peer) return { id, label: [title, members].filter(Boolean).join(" · ") };
		const { list, key } = plan.collection;
		return { id, label: members || title, [list]: row[list].map(item => ({ id: item[key], ...project(item) })) };
	}) };
	if (peer) {
		const { list, key, membership } = plan.collection, { parentKey } = membership.actions.operations.move;
		const links = rows.flatMap(row => row[list]);
		display[groups.default] = collection.defaultTarget(rows);
		display[plan.display] = data[list].map(row => ({ id: row[key], fields: project(row),
			[groups.targets]: links.filter(link => link[membership.foreignKey] === row[key]).map(link => link[parentKey]) }));
	}
	return display;
}

/** Bind a complete section form or one owned list to the same read/replace protocol. */
export function formEditor(plan, conversions, tables) {
	const { document, source, guard, table, split, require, blocked, conflict, refresh } = plan.form;
	const read = documentReader(plan, guard), edit = decode(plan.edit), writer = plan.operation && fieldsOf(plan);
	const actions = plan.actions && collectionOperations(plan.actions);
	const peerShape = plan.peer && decode(plan.peer.read);
	const configure = plan.categories && configuredFields(plan);
	const collection = plan.collection && collectionEdit(plan.collection, writer);
	const payload = !collection && !actions && documentPayload(plan.form.payload);
	const preserve = plan.profile && profilePreservation(plan, plan.profile, conversions);
	const choices = split && splitChoices(split), eligible = require && predicate(require);
	const check = editChecks(plan.checks);
	const formats = Object.entries(plan.formats ?? {}).map(([key, name]) => [key, conversions[name]]);
	const options = table && Object.entries(tables[table]).sort((a, b) => a[1].localeCompare(b[1]));
	const versionOf = revisionOf(plan.revision), draft = plan.draft && documentPayload(plan.draft);
	function project(row) {
		const fields = writer.project(row);
		if (typeof fields[plan.amount] === "number") fields[plan.amount] = String(fields[plan.amount]);
		if (plan.optional && errors(fields, edit.fields).length) throw Error("Invalid document fields");
		for (const name of plan.amounts ?? []) {
			if (plan.complete) fields[name] = String(fields[name] ?? "");
			else if (fields[name] != null) fields[name] = plan.normalizeSelectedOnly ? String(fields[name]) : canonicalNumber(String(fields[name]));
		}
		choices?.project(fields);
		return fields;
	}
	return async (host, keys) => {
		async function load() {
			const [view, peer] = await Promise.all([read(host, keys), plan.peer && host.readSection(plan.peer.section)]);
			if (peerShape && (errors(peer, peerShape).length || !collection.validPeer(view, peer))) throw Error("Invalid linked list");
			if (plan.form.empty?.some(name => view[document][name]?.length)) throw Error("Unsupported populated list");
			return { view, peer };
		}
		const { view: before, peer } = await load(), data = before[document];
		const settings = configure && await host.settings(), configured = configure?.(before, settings, project(data));
		const display = collection || actions ? listDisplay(plan, before, peer, project, collection, actions) :
			configured?.display ?? { fields: project(data) };
		if (table) display[table] = options;
		for (const name of plan.form.options ?? []) display[name] = tables[name];
		return { display, version: versionOf(before, peer, settings), multipart: false, prepare(input, version) {
			if (errors(input, edit).length) return null;
			if (input.version !== version) return { stale: true };
			if (collection || actions) {
				const change = actions ? actions.plan(input[plan.form.action], data, { input, keys, before })
					: collection.plan(data, keys[source], input, before, peer?.[document]);
				if (change.error) return { error: change.error };
				if (change.missing) return { missing: true };
				if (change.blocked) return { message: change.blocked };
				if (!change.created && !change.membershipId && jsonEqual(data, change.expected)) return { unchanged: true };
				let preserved = after => host.preserved(before, after);
				if (preserve) {
					const result = preserve(host, before, change.expected, input.fields, input);
					if (!result.preserved) return { blocked: conflict };
					preserved = result.preserved;
				}
				return { version, request: change.request ?? host.save(change.payload), requiresReply: !!change.created, async confirm(reply) {
					if (change.created && !change.bindCreated(reply)) return null;
					const { view: after, peer: linked } = await load();
					if (!preserved(after)) return null;
					return actions ? change.confirm(after[document]) && {} : collection.confirm(change, after[document], peer, linked);
				} };
			}
			const edits = structuredClone(input.fields);
			if (configured) for (const key of Object.keys(edits)) {
				if (!Object.hasOwn(display.fields, key)) return { error: "Unavailable section field" };
				if (jsonEqual(display.fields[key], edits[key])) delete edits[key];
			}
			const next = draft({ current: display.fields, changes: edits });
			const error = configured?.validate(next) || check(data, display.fields, edits, next) || choices?.compose(edits, next);
			if (error) return { error };
			for (const [key, format] of formats) if (edits[key] != null) edits[key] = format(edits[key]);
			const unchanged = { unchanged: plan.form.refreshUnchanged ? { version, ...display } : {} };
			if (!split && Object.entries(edits).every(([key, value]) => jsonEqual(value, display.fields[key]))) return unchanged;
			const expected = structuredClone(data);
			writer.apply(expected, edits, display.fields);
			const wanted = writer.comparable(expected);
			if (jsonEqual(wanted, writer.comparable(data))) return unchanged;
			if (eligible && !eligible(next)) return { message: blocked };
			return { version, request: host.save(payload({ expected })), requiresReply: false, async confirm() {
				const { view: after } = await load();
				if (!host.preserved(before, after) || !jsonEqual(writer.comparable(expected, true), writer.comparable(after[document], true))) return null;
				return refresh ? { version: await host.digest(versionOf(after)), fields: project(after[document]) } : {};
			} };
		} };
	};
}

/** Upload requires a fresh returned identity. Removal can be confirmed after a lost reply. */
function attachmentEditor(spec, document, comparable) {
	const upload = bindOperation(spec.upload), clear = bindOperation(spec.clear);
	const project = checkedProjection(spec.snapshot);
	const identity = decode(spec.identity), edit = decode(spec.edit);
	return (host, keys, before, load, form, version) => {
		const files = form?.getAll("file") ?? [], file = files[0];
		if (form?.getAll("version").length !== 1 || [...form.keys()].some(k => k !== "version" && k !== "file") ||
			files.length > 1 || files.length && (!(file instanceof File) || !file.name || !file.size) ||
			errors({ version: form.get("version"), metadata: keys[spec.upload.upload.metadata] }, edit).length) return null;
		if (form.get("version") !== version) return { stale: true };
		const current = responseValue(before[document], spec.path);
		if (current != null && errors(current, identity).length) return { message: "Invalid document identity" };
		if (!file && current == null) return { unchanged: true };
		const snapshot = view => project({ view, keys, normalized: comparable(view[document]) });
		const change = (file ? upload : clear)(snapshot(before), keys, file, async () => {
			const after = await load();
			if (!host.preserved(before, after)) throw Error("Unexpected linked changes");
			return snapshot(after);
		});
		return { version, request: change.request, requiresReply: change.requiresReply,
			async confirm(reply) { return file && reply === current ? null : change.confirm(reply); } };
	};
}

/** Edit one owner's document, sending a sparse collection but verifying the entire snapshot. */
export function keyedDocument(plan, conversions, tables = {}) {
	const { owner, target, document, display, sequence, effect, guard, linked, options, select } = plan.keyed;
	const memberPayload = documentPayload(plan.keyed.member), rootPayload = plan.keyed.root && documentPayload(plan.keyed.root);
	const relatedArgs = plan.keyed.related && checkedProjection(plan.keyed.related);
	const read = documentReader(plan, guard), edit = decode(plan.edit);
	const member = select ? plan.variants[select.member] : plan, writer = fieldsOf(member);
	const check = editChecks(plan.checks), { visibility, labelOrder } = plan.keyed;
	const versionOf = revisionOf(plan.revision), draft = plan.draft && documentPayload(plan.draft);
	const root = select ? plan.variants[select.root] : plan.root, main = root && fieldsOf(root);
	const list = select && plan.variants[select.collection], item = list && fieldsOf(list);
	const collection = list && collectionEdit(list.collection, item);
	const formats = Object.entries(member.formats).map(([key, name]) => [key, conversions[name]]);
	const related = effect && relatedRows(effect.records), settings = effect && decode(effect.settingsShape);
	const preserve = linked && profilePreservation(plan, linked.projection, conversions);
	const watch = linked?.records && relatedRows(linked.records), normalize = linked && conversions[linked.normalize];
	const clear = Object.values(plan.keyed.clear ?? {}).map(rule => ({
		selected: predicate(rule.selected), display: checkedProjection(rule.display),
		when: predicate(rule.when), allowed: predicate(rule.allowed), apply: checkedProjection(rule.apply),
	}));
	const choices = Object.fromEntries((options ?? []).map(name => [name, tables[name]]));
	const comparison = plan.keyed.comparison;
	const position = sequence && documentPayload(plan.keyed.position);
	const normalizeRow = documentPayload(comparison.row), normalizeSection = documentPayload(comparison.section);
	const matches = predicate(comparison.saved);
	function project(row) {
		const values = writer.project(row[target]);
		for (const rule of clear) Object.assign(values, rule.display({ selected: rule.selected(values) }));
		for (const key of plan.amounts ?? []) if (values[key] != null) values[key] = canonicalNumber(String(values[key]));
		for (const [key, format] of formats) values[key] = format.read(values[key]);
		return values;
	}
	function comparable(value, selected, changes) {
		const rows = value[plan.rows].map(row => {
			const body = writer.comparable(row[target]);
			if (row[owner] === selected) for (const [key, format] of formats)
				if (Object.hasOwn(changes, key)) body[key] = format.read(body[key]);
			return normalizeRow({ row, body });
		});
		if (plan.keyed.orderByOwner) rows.sort((a, b) => a[owner] - b[owner]);
		const source = { base: main ? main.comparable(value) : value, rows };
		if (list) source.items = value[list.listKey].map(row => item.comparable(row));
		return normalizeSection(source);
	}
	const attachment = plan.document && attachmentEditor(plan.document, document, comparable);
	return async (host, keys, multipart = false) => {
		const load = () => read(host, keys);
		const before = await load(), data = before[document], rows = data[plan.rows];
		const labels = new Map(before[display.labels].map(row => [row[display.key],
			display.name.map(field => row[field]).filter(Boolean).join(" ")]));
		const visible = visibility && responseValue(before, visibility.path);
		const projected = new Map(rows.map(row => {
			const fields = project(row);
			if (visibility && !visible) for (const key of visibility.fields) delete fields[key];
			return [row[owner], fields];
		}));
		const output = { ...choices, [display.list]: [...(labelOrder ? labels : projected).keys()].map(id => ({
			id, label: labels.get(id) || display.fallback + id, fields: projected.get(id) })) };
		if (visibility) output[visibility.display] = visible;
		if (root) output[root.display] = root.label ? { id: null, label: data[root.label] ?? root.fallback,
			fields: main.project(data) } : main.project(data);
		if (list) output[list.listKey] = data[list.listKey].map(row => ({
			id: row[list.collection.key], label: row[list.label], fields: item.project(row) }));
		if (attachment) output[plan.document.display] = responseValue(data, plan.document.path) != null;
		return { multipart, version: versionOf(before), display: output,
			async prepare(input, version) {
				if (multipart) return attachment(host, keys, before, load, input, version);
				if (errors(input, edit).length) return null;
				if (input.version !== version) return { stale: true };
				if (collection && input.kind === select.collection) {
					const change = collection.plan(data, keys[select.source], input);
					if (change.error) return { error: change.error };
					if (change.missing) return { missing: true };
					if (change.blocked) return { message: change.blocked };
					if (!change.payload || jsonEqual(comparable(data), comparable(change.expected))) return { unchanged: true };
					return { version, request: host.save(change.payload), requiresReply: false, async confirm() {
						const after = await load();
						return host.preserved(before, after) && collection.confirm(change, after[document], null, null, comparable);
					} };
				}
				const id = select ? input.id : input[owner], atRoot = root && id === null;
				const index = rows.findIndex(row => row[owner] === id);
				if (!atRoot && index < 0) return { missing: true };
				const expected = structuredClone(data), selected = expected[plan.rows][index];
				const changes = { ...input.fields }, current = atRoot ? main.project(data) : projected.get(id);
				if (Object.keys(changes).some(key => !Object.hasOwn(current, key))) return { error: "Unavailable section field" };
				for (const rule of clear) if (rule.when(input.fields)) {
					if (!rule.allowed(input.fields)) return { error: plan.keyed.conflicting };
					Object.assign(changes, rule.apply(input.fields));
				}
				const error = check(data, current, changes, draft?.({ current, changes }));
				if (error) return { error };
				for (const [key, format] of formats) if (changes[key] != null) changes[key] = format.write(changes[key]);
				if (atRoot) main.apply(expected, changes, current);
				else writer.apply(selected[target], changes, current);
				const next = atRoot ? main.project(expected) : project(selected);
				if (jsonEqual(current, next) || jsonEqual(comparable(data, id, changes), comparable(expected, id, changes)))
					return { unchanged: true };
				if ((atRoot ? root : member).required?.some(key => !next[key])) return null;
				if (sequence) expected[sequence.rows] = expected[sequence.rows].map((row, value) => position({ row, value }));
				const payload = (atRoot ? rootPayload : memberPayload)({ expected, input, selected: selected ?? null });
				let verify, preserved = after => host.preserved(before, after);
				if (linked) {
					const result = preserve(host, before, expected, changes, input);
					if (result.protected) return { blocked: linked.protected };
					if (!result.preserved) return { blocked: linked.conflict };
					preserved = result.preserved;
					if (result.watched) {
						const [from, to] = result.watched.map(normalize);
						verify = await watch(host.readJson, relatedArgs({ keys, input, selected, before }),
							{ normalize, changed: from !== to && [from, to] });
					}
				}
				if (effect) {
					const starting = current[effect.field] !== effect.to && changes[effect.field] === effect.to;
					const config = starting && await host.settings();
					if (starting && errors(config, settings).length) throw Error("Invalid effect settings");
					verify = await related(host.readJson, relatedArgs({ keys, input, selected, before }), {
						expect: starting && (responseValue(config, effect.setting) ?? effect.default) });
				}
				return { version, request: host.save(payload), requiresReply: false, async confirm() {
					const [after, result] = await Promise.all([load(), verify ? verify() : {}]);
					return result && preserved(after) &&
						matches({ expected: comparable(expected, id, changes), saved: comparable(after[document], id, changes) }) ? result : null;
				} };
			} };
	};
}

// Match drafts one-to-one even when the source reorders them and assigns keys. Identical drafts have no
// unambiguous match, so they are deliberately left unconfirmed.
function matchDrafts(expected, actual, key, assign) {
	if (!Array.isArray(expected) || !Array.isArray(actual)) return expected === actual;
	const ids = actual.map(row => row[key]).filter(id => id != null);
	if (new Set(ids).size !== ids.length) return false;
	const reserved = new Set(expected.map(row => row[key]));
	const remaining = [...actual];
	for (const row of expected) {
		const matches = saved => row[key] == null
			? !reserved.has(saved[key]) && Number.isSafeInteger(saved[key]) && saved[key] > 0 && jsonEqual(assign({ row, value: saved[key] }), saved)
			: jsonEqual(row, saved);
		const index = remaining.findIndex(matches);
		if (index < 0 || remaining.findLastIndex(matches) !== index) return false;
		remaining.splice(index, 1);
	}
	return !remaining.length;
}

function memberships({ actions, foreignKey, destination, ambiguous, noDefault, match, generated, context, savedContext }, memberKey) {
	const { collection, record, key, index, owner } = actions;
	const { child, childKey, parentKey } = actions.operations.move;
	const operator = collectionOperations(actions);
	const projectLink = checkedProjection(generated);
	const projectContext = documentPayload(context), confirmContext = predicate(savedContext);
	const pairs = Object.entries(match);
	const links = (rows, id) => rows.flatMap(entry => entry[child]).filter(link => link[foreignKey] === id);
	function defaultTarget(rows) {
		return rows.length === 1 || rows[0][record][index] < rows[1][record][index] ? rows[0][record][key] : null;
	}
	return {
		defaultTarget,
		valid(view, peer) {
			const rows = peer.data[collection];
			if (!rows.length || pairs.some(([left, right]) => !jsonEqual(responseValue(peer, left), responseValue(view, right)))) return false;
			const parents = new Set(), identities = new Set(), members = new Set(view.data[child].map(row => row[memberKey]));
			// Canonicalize both snapshots before versioning or comparing them.
			rows.sort((a, b) => a[record][index] - b[record][index] || a[record][key] - b[record][key]);
			for (const entry of rows) {
				const id = entry[record][key];
				if (parents.has(id) || entry[record][owner] !== peer[owner]) return false;
				parents.add(id);
				for (const name of actions.children) entry[name].sort((a, b) => a[childKey] - b[childKey]);
				for (const link of entry[child]) {
					if (identities.has(link[childKey]) || link[owner] !== peer[owner] || link[parentKey] !== id ||
						!members.has(link[foreignKey])) return false;
					identities.add(link[childKey]);
				}
			}
			return true;
		},
		plan(change, peer, input, owner) {
			const rows = peer[collection], to = input.fields?.[destination];
			if (to != null) {
				const matches = links(rows, change.id);
				if (change.creating || matches.length !== 1) return { error: ambiguous };
				if (!rows.some(row => row[record][key] === to)) return { missing: true };
				if (matches[0][parentKey] === to) return change;
				const move = operator.plan("move", peer, { input, owner, link: matches[0] });
				return move.blocked ? move : { ...change, membershipId: matches[0][childKey], confirmMove: move.confirm, request: move.request };
			}
			if (change.creating) {
				change.destination = defaultTarget(rows);
				if (change.destination === null) return { blocked: noDefault };
			}
			return change;
		},
		confirm(change, before, after, expectedRows, id) {
			if (!confirmContext({ expected: projectContext({ before, records: expectedRows }), after })) return false;
			if (change.confirmMove) return change.confirmMove(after.data);
			const expected = structuredClone(before.data), rows = expected[collection];
			if (change.creating) {
				const added = links(after.data[collection], id);
				if (added.length !== 1) return false;
				const list = rows.find(row => row[record][key] === change.destination)[child];
				list.push(projectLink({ added: added[0], before, destination: change.destination, id }));
				list.sort((a, b) => a[childKey] - b[childKey]);
			} else if (change.removed != null) {
				for (const row of rows) row[child] = row[child].filter(link => link[foreignKey] !== change.removed);
			}
			return jsonEqual(expected, after.data);
		},
	};
}

/** Bind one collection policy to its already decoded document writer. */
export function collectionEdit(spec, writer) {
	if (spec.effect !== "collection") throw Error("Expected a collection edit");
	const payload = documentPayload(spec.payload);
	const insert = checkedProjection(spec.insert), savedDocument = predicate(spec.saved), assigned = predicate(spec.assigned);
	const initial = spec.insert.fields.defaults;
	const overlay = documentPayload(spec.overlay), reset = spec.reset && documentPayload(spec.reset);
	const validation = checkedProjection(spec.validation);
	const guardDefaults = Object.entries(initial).map(([field, value]) => [[field], value]);
	const { list, key, owner, parent, sequence, membership, order, drafts } = spec;
	const guards = spec.guards.map(rule => ({ ...rule, when: decode(rule.when), require: decode(rule.require) }));
	const relation = membership && memberships(membership, key);
	const byKey = (a, b) => a[key] - b[key];
	const rows = (data, value) => parent ? data[parent.list].find(row => responseValue(row, parent.key) === value)?.[list] : data[list];
	const comparable = row => {
		const value = writer.comparable(row);
		if (!spec.compareFields) return value;
		for (const field of spec.omitNull ?? []) value[field] ??= null;
		return writer.project(value);
	};
	const generated = documentPayload(spec.generated), draftId = drafts && documentPayload(spec.draftId);
	const position = spec.position && documentPayload(spec.position);
	const reindex = items => items.forEach((row, value) => { items[value] = position({ row, value }); });
	return {
		defaultTarget: relation?.defaultTarget,
		validPeer: relation?.valid,
		plan(data, sourceId, input, context, peer) {
			const { id, fields } = input, value = input[owner];
			if (id === null && fields === null) return { error: "Choose a row to remove" };
			const expected = structuredClone(data);
			const selected = spec.owners ? context[spec.owners].find(row => row[key] === value) :
				parent && expected[parent.list].find(row => responseValue(row, parent.key) === value);
			const items = parent ? selected?.[list] : expected[list];
			if (!items || owner && !selected) return { missing: true };
			const index = items.findIndex(row => row[key] === id && (!owner || row[owner] === value));
			const current = items[index];
			if (id !== null && !current) return { missing: true };
			const change = { expected, owner: value, id: fields ? id : null, creating: id === null, removed: fields ? null : id };
			if (relation && fields?.[membership.destination] != null) return relation.plan(change, peer, input, sourceId);
			if (!fields) items.splice(index, 1);
			else if (spec.promote && fields[spec.promote]) {
				if (!current) return { error: "Select an existing row" };
				if (items.find(row => row[owner] === value) === current) return { expected: data };
				items.unshift(...items.splice(index, 1));
			} else {
				const source = { sourceId, input };
				if (owner) source.selected = selected;
				if (sequence) {
					source.position = current?.[sequence.field] ?? items.reduce((n, row) => Math.max(n, row[sequence.field] + 1), 0);
					if (source.position > sequence.max) return { blocked: sequence.blocked };
				}
				const seed = !current && insert(source);
				const next = !current ? seed.row : reset ? reset({ current }) : structuredClone(current);
				const defaults = !current ? seed.defaults : order === "append" ? overlay({ defaults: initial, fields: writer.project(current) }) : null;
				writer.apply(next, defaults ? overlay({ defaults, fields }) : fields);
				const unchanged = current && jsonEqual(comparable(current), comparable(next));
				if (!unchanged || spec.validateUnchanged) {
					const projected = validation({ fields: withDefaults(writer.project(next), guardDefaults), view: context });
					for (const guard of guards)
						if (!errors(projected, guard.when).length && errors(projected, guard.require).length) return { error: guard.message };
				}
				if (unchanged) return { expected: data };
				if (current && order === "append") items.splice(index, 1);
				if (current && order !== "append") items[index] = next;
				else items.push(next);
			}
			if (spec.reindex || !fields && spec.reindexRemoved) reindex(items);
			if (spec.sibling) reindex(expected[spec.sibling.list]);
			change.payload = payload({ expected });
			return relation ? relation.plan(change, peer, input, sourceId) : change;
		},
		confirm(change, data, before, after, normalize = value => value) {
			const expected = structuredClone(change.expected), actual = structuredClone(data);
			const wanted = rows(expected, change.owner), saved = rows(actual, change.owner);
			if (!saved || wanted.length !== saved.length) return null;
			const id = change.creating ? assignedId(wanted, saved, key, generated) : change.id;
			if (change.creating && (!id || !assigned({ expected: wanted.find(row => row[key] === id),
				saved: saved.find(row => row[key] === id) }))) return null;
			if (order === "append") wanted.sort(byKey);
			for (const items of [wanted, saved]) {
				if (order === "key") items.sort(byKey);
				for (const [i, row] of items.entries())
					if (spec.normalize === "all" || spec.normalize === "selected" && row[key] === id)
						items[i] = writer.comparable(row);
			}
			if (spec.omitNull && id !== null) {
				const row = wanted.find(item => item[key] === id), stored = saved.find(item => item[key] === id);
				if (!stored) return null;
				for (const field of spec.omitNull) if (row[field] === null && !Object.hasOwn(stored, field)) delete row[field];
			}
			if (drafts) {
				if (!matchDrafts(expected[drafts], actual[drafts], key, draftId)) return null;
				delete expected[drafts];
				delete actual[drafts];
			}
			if (!savedDocument({ expected: normalize(expected), saved: normalize(actual) }) ||
				relation && !relation.confirm(change, before, after, wanted, id)) return null;
			return spec.result ? { [spec.result]: id } : {};
		},
	};
}

// EOF
