/** Module: creation — render a closed create document and verify its generated identities and links. */
import { decode, errors } from "hexa/shapes.js";
import { responseValue, writeRequest } from "./requests.js";
import { bindStage, stageValue, transitionReads } from "./transitions.js";
import { decimalText, jsonEqual } from "./values.js";
import { documentUpdate } from "./writing.js";

const at = (row, path) => path.reduce((value, key) => value?.[key], row);
const checkRow = stage => {
	const check = bindStage(stage);
	return (snapshot, keys) => check(snapshot, keys, () => ({}));
};

function linkedRows(spec) {
	const before = checkRow(spec.before), after = checkRow(spec.after), added = decode(spec.added);
	return async (read, keys, members) => {
		const rows = (await read([spec.read], keys))[spec.read];
		await Promise.all(rows.map((row, index) => before({ row }, { ...keys, member: members[index] })));
		return async (saved, values) => {
			const links = responseValue(saved, spec.rows);
			if (links.length !== members.length) return false;
			for (const [index, original] of rows.entries()) {
				const row = saved[spec.read][index];
				await after({ row, link: links[index] }, { ...values, index, member: members[index] });
				const fresh = item => item[spec.key] === values[spec.identity];
				const additions = row[spec.collection].filter(fresh);
				if (!jsonEqual(original[spec.preserve], row[spec.preserve]) || additions.length !== 1 ||
					errors(additions[0], added).length || !jsonEqual(original[spec.collection], row[spec.collection].filter(item => !fresh(item))))
					return false;
			}
			return true;
		};
	};
}

/** Bind once. Recovery is a lookup by a caller-stable reference, never another create. */
export function creationCommand(plan, conversions, verifyDetail) {
	const { available, distinct, recover, match } = plan;
	const inputShape = decode(plan.input), replyShape = decode(plan.reply);
	const availableShape = available && decode(available.shape), matchShape = match && decode(match.shape);
	const writer = documentUpdate(plan.writer), confirm = bindStage(plan.confirm);
	const links = plan.links && linkedRows(plan.links);
	const checks = (plan.checks ?? []).map(bindStage);
	const selections = plan.selections ?? [];
	const fields = Object.entries(plan.fields), identities = Object.entries(plan.identities);
	const convert = (value, rule) => rule.convert ? conversions[rule.convert](value, rule) : value;
	const field = (input, rule) => rule.source ? convert(at(input, rule.source) ?? rule.default ?? null, rule) : null;
	return {
		company: plan.company, options: plan.options,
		lock: recover && (input => field(input, plan.fields[recover.lock])),
		valid(input) {
			return !errors(input, inputShape).length && (!distinct || new Set(input[distinct]).size === input[distinct].length) &&
				selections.every(key => new Set(input[key]).size === input[key].length);
		},
		async prepare(input, keys, readJson) {
			const read = transitionReads(plan, readJson);
			for (const key of plan.parameters ?? []) keys[key] = input[key];
			const values = Object.fromEntries(fields.map(([key, rule]) => [key, field(input, rule)]));
			if (checks.length) {
				const args = { ...keys, ...Object.fromEntries(Object.entries(values).filter(([, value]) => value != null)) };
				for (const check of checks) await check({}, args, read);
				if (args.members) {
					keys.members = args.members;
					if (selections.some(key => input[key].some(id => !keys.members.includes(id)))) return { blocked: true };
				}
			}
			if (distinct) keys[distinct] = input[distinct];
			if (recover) {
				keys[recover.lock] = values[recover.lock];
				keys.reference = recover.prefix + input[recover.source];
			}
			if (available && input[distinct].length) {
				const rows = (await read([available.read], keys))[available.read];
				const active = new Set(rows.filter(row => !errors(row, availableShape).length).map(row => row[available.key]));
				if (input[distinct].some(key => !active.has(key))) return { blocked: true };
			}
			const verifyLinks = links && await links(read, keys, input[distinct]);
			const request = writeRequest(plan.request, keys);
			writer.apply(request.body, values);
			for (const [key, { derive }] of fields) if (derive) values[key] = convert(values[derive.field], derive);

			async function verify(ids) {
				const saved = {}, args = { ...keys, ...ids };
				await confirm(saved, args, read);
				if (match) {
					saved.match = responseValue(saved, match.rows).find(row => !errors(row, matchShape).length &&
						match.keys.every(key => row[key] === args[key]) && match.fields.every(key => row[key] === values[key]));
					if (!saved.match) return false;
				}
				for (const [key, rule] of fields) {
					if (rule.generatedIfNull && values[key] === null) continue;
					const actual = stageValue(saved, rule.verify) ?? null;
					if (rule.decimal && actual !== null && values[key] !== null) {
						if (decimalText(actual) !== decimalText(values[key])) return false;
					} else if (!jsonEqual(actual, values[key])) return false;
				}
				if (verifyDetail && !verifyDetail(saved, input)) return false;
				return !verifyLinks || verifyLinks(saved, args);
			}
			async function lookup() {
				const rows = responseValue(await read(["lookup"], keys), recover.rows);
				if (!Array.isArray(rows)) throw Error("Invalid creation lookup");
				if (!rows.length) return null;
				if (rows.length === 1 && responseValue(rows[0], recover.reference) === keys.reference) {
					const tuple = identities.map(([name]) => responseValue(rows[0], recover.identities[name]));
					const ids = identify(tuple);
					if (ids && await verify(ids).catch(() => false)) return { result: "applied", ...ids };
				}
				return { result: "duplicate" };
			}
			function identify(reply) {
				return errors(reply, replyShape).length ? null :
					Object.fromEntries(identities.map(([name, path]) => [name, at(reply, path)]));
			}
			if (recover) {
				const existing = await lookup();
				if (existing) return existing;
			}
			return { request, identity: true, async reconcile(status, reply) {
				if (status >= 400 && status < 500) return { result: "rejected" };
				const ids = identify(reply);
				if (ids) {
					const applied = await verify(ids).catch(() => false);
					const output = plan.result ? Object.fromEntries(plan.result.map(key => [key, ids[key]])) : ids;
					return { result: applied ? "applied" : "unconfirmed", ...(applied || !plan.result ? output : {}) };
				}
				if (!recover) return { result: plan.unknown ?? "uncertain" };
				const found = await lookup().catch(() => null);
				return found?.result === "applied" ? found : { result: "unconfirmed" };
			} };
		},
	};
}

// EOF
