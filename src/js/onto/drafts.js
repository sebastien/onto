/** Module: drafts — project named form controls into closed session command inputs. */

const omit = Symbol("absent");

function observations(groups, current) {
	const result = Object.create(null);
	for (const { from, index, value, keys, unless } of groups) {
		if (unless && current[unless]) continue;
		const source = from ? current[from] : current;
		if (index) {
			if (!Array.isArray(source)) throw Error("Missing displayed rows");
			for (const row of source) {
				const key = row[index];
				if (!keys.includes(key) || Object.hasOwn(result, key) || !Object.hasOwn(row, value))
					throw Error("Invalid displayed row");
				result[key] = row[value];
			}
		} else for (const key of keys) {
			if (!source || !Object.hasOwn(source, key) || Object.hasOwn(result, key)) throw Error("Invalid displayed field");
			result[key] = source[key];
		}
	}
	return result;
}

function inputOrder(fields, form) {
	const byName = new Map(fields.map(rule => [rule.key, rule]));
	return [...form.keys()].map(key => byName.get(key)).filter(Boolean);
}

function field(rule, form, current, context, prefix) {
	const { key, type, compare } = rule;
	const name = prefix + (rule.from ?? key);
	if (rule.when && form.get(rule.when[0]) !== rule.when[1] ||
		rule.and && form.get(rule.and[0]) !== rule.and[1]) return null;
	if (rule.enabled && !context[rule.enabled]) return omit;
	if (type === "current") return current[rule.from ?? key];
	if (type === "currentNumber") return Number(current[rule.from]);
	if (type === "snapshot") return current;
	if (type === "weightedSum") return rule.parts.reduce((sum, [part, factor]) => {
		const value = Number(current[part]);
		return sum + (Number.isFinite(value) ? value * factor : 0);
	}, 0);
	if (type === "localOffset") {
		const value = form.get(name);
		const parts = typeof value === "string" && /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)$/.exec(value);
		const date = new Date(value);
		// A nonexistent local time is normalized forward by Date. Reject that rollover.
		if (!parts ||
			[date.getFullYear(), date.getMonth() + 1, date.getDate(), date.getHours(), date.getMinutes()]
				.some((part, i) => part !== Number(parts[i + 1])))
			throw Object.assign(Error(rule.error), { status: 400 });
		return date.getTimezoneOffset();
	}
	if (type === "records") return current[rule.from].filter(row => !row[rule.exclude])
		.map(row => project(rule.fields, form, row, context));
	if (type === "map") return current[rule.from].map(row => project(rule.fields, form, row, context));
	if (type === "stringValue" || type === "integerValue") {
		const value = current[rule.from];
		return value == null || value === "" ? null : type === "integerValue" ? Number(value) : String(value);
	}
	if (type === "inline") {
		const input = form.get(name);
		if (rule.display && input === current[rule.display].replace(/\r\n?/g, "\n")) return current[key];
		const conversion = rule.convert[current[rule.format]];
		if (input === "" && (conversion || rule.clear)) return null;
		return conversion === "boolean" ? input === "true" : conversion === "number" ? Number(input) : input;
	}
	if (type === "constant") return rule.value && typeof rule.value === "object" ? structuredClone(rule.value) : rule.value;
	if (type === "context") return context[rule.from];
	if (type === "ids") return context[rule.from].map(row => row[rule.member]);
	if (type === "checked") return form.has(name);
	if (type === "numbers") return context.single && rule.carry ? current[key] : form.getAll(name).map(Number);
	if (type === "sorted") {
		if (context.single && context.active !== key) return omit;
		const values = form.getAll(name).sort();
		return JSON.stringify(current[key]) === JSON.stringify(values) ? omit : values;
	}
	if (type === "set") {
		if (context.single && context.active !== key) return omit;
		const values = form.getAll(name), previous = current[key];
		if (!values.length && rule.requiredUnless && Object.entries(rule.requiredUnless).some(([field, exception]) =>
			(context.single ? current[field] : form.get(field) ?? current[field]) !== exception))
			throw Object.assign(Error(rule.error), { status: 400 });
		return values.length === previous.length && values.every(item => previous.includes(item)) ? omit : values;
	}
	if (type === "patch") {
		if (rule.index) {
			const index = context[rule.index];
			if (index === undefined) return current[key];
			if (!Number.isSafeInteger(index) || index < 0 || index >= current[key].length) throw Error("Invalid replacement index");
			return current[key].map((row, i) => i === index
				? { ...row, ...project(rule.fields, form, row, context, `${index}.`) } : row);
		}
		if (rule.fields) return context.index === undefined
			? { ...current[key], ...project(rule.fields, form, current[key], context) } : current[key];
		if (Object.keys(current).some(key => !rule.keys.includes(key))) throw Error("Unexpected observed draft field");
		const value = { ...current };
		for (const key of rule.keys) if (Object.hasOwn(current, key) && form.has(key)) value[key] = form.get(key) || null;
		if (!context.single) for (const { key, when, trim } of rule.clear ?? []) {
			if (!Object.hasOwn(value, key)) continue;
			if (value[when[0]] !== when[1]) value[key] = null;
			else if (trim) value[key] = value[key]?.trim() || null;
		}
		return value;
	}
	if (type === "object") {
		if (rule.nullWhen) {
			if ((current[rule.nullWhen] === true) !== (form === null)) throw Error("Mismatched form action");
			if (form === null) return null;
		}
		if (rule.observe) {
			const source = observations(rule.observe, current);
			return project(rule.fields.filter(child => Object.hasOwn(source, child.key)), form, source, context, prefix);
		}
		if (rule.ifPresent && !rule.fields.some(child => form.has(child.from ?? child.key))) return omit;
		const source = rule.nested ? current[rule.from ?? key] ?? rule.defaults ?? {} : current;
		const children = rule.order === "input" ? inputOrder(rule.fields, form) : rule.fields;
		const nested = project(children, form, source, context, prefix);
		if (rule.carry && context.single) return { ...source, ...nested };
		return rule.optional && !Object.values(nested).some(Boolean) ? null : nested;
	}
	if (type === "rows") return context[rule.from].map(id =>
		project(rule.fields, form, {}, context, rule.prefix.replace("{id}", id)));
	if (rule.replace && context.single && !form.has(name)) return current[key] ?? null;
	if (rule.fallback && !form.has(name)) return current[key];
	if (type === "checkbox") return context.single ? form.get(name) === "true" : form.has(name);
	if ((compare || rule.present) && !form.has(name)) return omit;
	const entry = form.get(name);
	const raw = rule.other && entry === rule.other[0] ? form.get(rule.other[1]) : entry;
	if (rule.preserveLines && raw === (current[key] ?? "").replace(/\r\n?/g, "\n")) return current[key];
	if (type === "raw") return raw;
	if (type === "emptyNull") return raw || null;
	const text = String(raw ?? ""), value = text.trim(), previous = current[key];
	if (type === "trim") return value;
	if (type === "unchanged" && text === (previous ?? "")) return previous ?? null;
	if (compare === "raw" && text === previous) return omit;
	if (compare === "inputLines" && text === String(previous ?? "").replace(/\r\n?/g, "\n")) return omit;
	if (type === "notes") return text === String(previous ?? "").replace(/\r\n?/g, "\n") ? previous || null : value ? text : null;
	if (type === "blankNull") return value ? text : null;
	if (compare === "nullable" && (value || null) === (previous ?? null)) return omit;
	if (compare === "trim" && value === String(previous ?? "").trim()) return omit;
	if (compare === "display" && value === String(previous ?? "")) return omit;
	if (compare === "lines" && value === String(previous ?? "").replace(/\r\n?/g, "\n")) return omit;
	if (!value) return rule.skipBlank ? omit : null;
	if (type === "boolean") return value === "true";
	if (type === "number") return Number(value);
	if (type === "upper") return value.toUpperCase();
	if (type === "text" || type === "unchanged") return value;
	throw Error("Unknown form conversion");
}

function admitted(rule, value, form, current, prefix) {
	const condition = rule.ifCurrent;
	if (condition && current[condition[0]] !== condition[1]) return true;
	switch (rule.guard) {
	case "required": return Array.isArray(value) ? value.length > 0 : Boolean(value);
	case "submitted": return form.has(prefix + (rule.from ?? rule.key));
	case "selected": {
		const rows = current[rule.choices];
		return Array.isArray(rows) && value.length > 0 && value.every(id => rows.filter(row => row[rule.member] === id).length === 1);
	}
	case "notBefore": return !value || !current[rule.start] || current[rule.start] <= value;
	case "nonblank": return typeof value === "string" && value.trim() !== "";
	case "visible": return typeof value === "string" && value.split(/<\/(?:p|h[1-6]|li|tr)>|<br\s*\/?>|\n/i)
		.some(line => line.replace(/<[^>]*>/g, "").replaceAll("&nbsp;", " ").trim());
	case "digits": return value === null || /^\d+$/.test(form.get(prefix + (rule.from ?? rule.key)).trim());
	case "positive": return Number.isSafeInteger(value) && value > 0;
	case "optionalCount": return value === null || Number.isSafeInteger(value) && value >= 0;
	default: throw Error("Unknown draft guard");
	}
}

function project(fields, form, current, context, prefix = "") {
	const result = {};
	for (const rule of fields) {
		if (rule.type === "measurement") {
			const { key, unit, compound } = rule;
			if (context.single && !form.has(key)) continue;
			const choice = context.single ? current[unit] : form.get(unit) || null;
			const changed = choice !== current[unit];
			const raw = form.get(key);
			let value = raw ? Number(raw) : form.has(key) || changed ? null : current[key];
			if (!context.single && compound && choice === compound.value) {
				const parts = compound.parts.map(([key]) => form.get(key));
				value = parts.some(Boolean) ? parts.reduce((sum, part, i) => sum + Number(part) * compound.parts[i][1], 0) : null;
			}
			if (changed) result[unit] = choice;
			if (value !== current[key] || changed && current[key] != null) result[key] = value;
			continue;
		}
		if (rule.type === "included") {
			if (form.has(rule.key)) {
				const included = current[rule.key] || rule.members.some(key => current[key] != null);
				if (String(included) !== form.get(rule.key)) result[rule.key] = form.get(rule.key) === "true";
			}
			continue;
		}
		if (rule.parent && result[rule.parent] === false) continue;
		const value = field(rule, form, current, context, prefix);
		if (value !== omit && rule.guard && !admitted(rule, value, form, current, prefix))
			throw Object.assign(Error(rule.error), { status: 400 });
		if (value !== omit) result[rule.key] = value;
		if (rule.parent && value !== omit && value && form.get(rule.parent) === "false") result[rule.parent] = true;
	}
	return result;
}

/** A single observed value, never an identity, component or previous value from the form. */
export function correctionValue(rule, form, observed) {
	const { was } = observed;
	if (rule.type === "alternate") {
		const choices = observed[rule.from];
		if (form !== undefined || !Array.isArray(choices) || choices.length !== 2 ||
			!choices.includes(was) || choices[0] === choices[1]) throw Error("No unique alternative");
		return choices.find(value => value !== was);
	}
	const entries = form.getAll(rule.from);
	if (entries.length !== 1 || typeof entries[0] !== "string") throw Error("Expected one correction value");
	return field({ ...rule, key: "value" }, form, { value: was }, {}, "");
}

/** Resolve an opened editor and admit only its selected control, including an empty checklist. */
export function inlineSubmission(plan, name, variant, active, control, submitter, form, current) {
	if (!plan || !Object.hasOwn(plan.editors, name) || typeof control !== "string" || submitter?.value !== control) return;
	const variants = plan.editors[name];
	const selected = plan.byControl.includes(name) ? control : variant;
	if (!Object.hasOwn(variants, selected)) return;
	const available = plan.available[name];
	if (available && (!Array.isArray(current?.[available]) || !current[available].includes(control))) return;
	const controls = variants[selected];
	const indexed = plan.indexed[name];
	const match = indexed && /^(0|[1-9]\d*)\.(.+)$/.exec(control);
	const key = match ? `{index}.${match[2]}` : control;
	if (!Object.hasOwn(controls, key) || control.startsWith("{index}.")) return;
	let index;
	if (match) {
		index = Number(match[1]);
		const rows = current?.[indexed.rows], condition = indexed.when[match[2]];
		if (!Array.isArray(rows) || !Object.hasOwn(rows, index) || !rows[index] ||
			(condition && rows[index][condition[0]] !== condition[1])) return;
	}
	const rule = plan.actions[controls[key]];
	if (!rule) return;
	if (submitter.name === "edit" && !active) return { active: { name, variant: selected, route: control, index } };
	if (active?.name !== name || active.variant !== selected || active.route !== control || active.index !== index || submitter.name !== rule.action) return;
	const values = form.getAll(control);
	if (values.length < rule.min || values.length > rule.max || (rule.unique && new Set(values).size !== values.length) ||
		values.some(value => typeof value !== "string") || [...form.keys()].some(key => key !== control)) return;
	return { form };
}

/** Bind precompiled form variants; no control can select a destination field. */
export function formDrafts(plans, inline) {
	const patterns = new Map();
	for (const variants of Object.values(plans)) for (const plan of Object.values(variants))
		if (plan.patterns) patterns.set(plan, plan.patterns.map(source => new RegExp(source, "i")));
	const draft = (name, form, current = {}, context = {}) => {
		const variant = context.variant ?? "default";
		if (!Object.hasOwn(plans, name) || !Object.hasOwn(plans[name], variant))
			throw Error("Unknown draft or form variant");
		const plan = plans[name][variant];
		if (typeof current === "string" && patterns.has(plan)) {
			const text = current.trim();
			const match = patterns.get(plan).find(pattern => pattern.test(text))?.exec(text);
			if (!match) throw Object.assign(Error("Invalid input format."), { status: 400 });
			current = Object.fromEntries(plan.fields.map(({ from }) => [from, match.groups?.[from] ?? ""]));
		}
		if (plan.multipart) {
			const result = new FormData();
			for (const key of plan.multipart) {
				const files = form.getAll(key);
				if (files.length !== 1 || !(files[0] instanceof File) || !files[0].size)
					throw Object.assign(Error("Choose one non-empty file."), { status: 400 });
				result.append(key, files[0]);
			}
			for (const field of plan.text ?? []) {
				const key = field.replace(/\?$/, ""), values = form.getAll(key);
				if (!values.length && field.endsWith("?")) continue;
				if (values.length !== 1 || typeof values[0] !== "string")
					throw Object.assign(Error("Invalid form field."), { status: 400 });
				result.append(key, values[0]);
			}
			if (plan.closed && [...form.keys()].some(key => !result.has(key)))
				throw Object.assign(Error("Unexpected form field."), { status: 400 });
			return result;
		}
		if (plan.closed) {
			if (Object.keys(current).some(key => !plan.fields.some(rule => rule.from === key)))
				throw Object.assign(Error("Unexpected observed field."), { status: 400 });
			return project(plan.fields.filter(rule => Object.hasOwn(current, rule.from)), form, current, context);
		}
		if (plan.order === "sections") {
			const source = current[plan.key], result = {}, seen = new Set();
			const selected = rule => !context.single || context.active === rule.key;
			for (const section of current[plan.from]) {
				const id = section[plan.select];
				if (!Object.hasOwn(plan.groups, id) || seen.has(id)) throw Error("Unknown or duplicate form section");
				seen.add(id);
				const rules = plan.groups[id].filter(selected);
				Object.assign(result, project(rules, form, source, { ...section, single: context.single, active: context.active }));
			}
			const optional = plan.fields.filter(rule => selected(rule) && Object.hasOwn(source, rule.key));
			return { [plan.key]: { ...result, ...project(optional, form, source, context) } };
		}
		if (plan.order === "input") return project(inputOrder(plan.fields, form), form, current, context);
		if (plan.match) {
			if (Object.entries(plan.match).some(([key, value]) => current[key] !== value))
				throw Error("Mismatched draft observation");
			return project(plan.fields, form, current, context);
		}
		return project(plan, form, current, context);
	};
	draft.inline = inlineSubmission.bind(null, inline);
	return draft;
}

// EOF
