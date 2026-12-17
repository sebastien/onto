"""Bind response admission contracts before producing source observations."""

import json

from hexa.shapes import decode, errors

from .responses import ViewDocument, ViewReadError
from .requests import writeRequest


class OutsideView(ViewReadError):
	reason = "OutsideView"


class IncompleteList(ViewReadError):
	reason = "IncompleteList"


MISSING = object()


def at(row, path):
	for step in path.split("."):
		if isinstance(row, list) and step.isdigit() and int(step) < len(row):
			row = row[int(step)]
		elif isinstance(row, dict) and step in row:
			row = row[step]
		else:
			return MISSING
	return row


def array(row, path):
	items = at(row, path) if path else row
	if not isinstance(items, list):
		raise ValueError(f"Expected a collection at {path}")
	return items


def replace(row, path, value):
	if not path:
		return value
	name, _, rest = path.partition(".")
	return {**row, name: replace(row[name], rest, value) if rest else value}


def fields(spec):
	checks = [(path, decode(rule["check"])) for path, rule in spec.items()]
	return lambda row: all((value := at(row, path)) is not MISSING and not errors(value, shape) for path, shape in checks)


def match(row, rule, key):
	for path, expected in rule.items():
		value = at(row, path)
		if expected == "$input":
			if type(value) is not int or value <= 0:
				raise ValueError(f"Invalid reference at {path}")
			expected = key
		if type(value) is not type(expected) or value != expected:
			return False
	return True


def bindRead(contract, identity, conversions):
	"""Compile a read's predicates once; each invocation owns its output and absence evidence."""
	def valid(value):
		return value is not MISSING and not errors(value, identity)

	def bind(rule):
		check, admit, retained = (fields(rule.get(name, {})) for name in ("fields", "admit", "retained"))
		cases = {name: bind(case) for name, case in rule.get("cases", {}).items()}
		children = [(child, bind(child)) for child in rule.get("collections", [])]

		def select(row, parent, key, empty, inputs):
			if cases:
				name = at(row, rule["discriminator"])
				if not isinstance(name, str):
					raise ValueError(f"Invalid discriminator at {rule['discriminator']}")
				kind = name.rsplit(".", 1)[-1]
				if kind not in cases:
					raise ValueError(f"{rule['unknown']} {kind}")
				return cases[kind](row, parent, key, empty, inputs)
			for path in rule.get("ids", []):
				if type(at(row, path)) is not type(key) or at(row, path) != key:
					raise ValueError(f"{path.split('.')[-1]} does not match the requested record")
			if not admit(row):
				raise OutsideView("Record outside the requested population")
			for path, other in rule.get("same", {}).items():
				expected = at(parent, other[8:]) if other.startswith("$parent.") else at(row, other)
				if not valid(expected) or type(at(row, path)) is not type(expected) or at(row, path) != expected:
					raise ValueError(f"{path.split('.')[-1]} does not match the requested record")
			if not check(row):
				raise ValueError(f"Invalid fields at {rule.get('path', 'root')}")
			for child, project in children:
				path = child["path"]
				items = array(row, path)
				result = [value for item in items if (value := project(item, row, key, empty, inputs)) is not MISSING]
				for name, candidates in (("contains", items), ("require", result)):
					if name in child and not any(match(item, child[name], key) for item in candidates):
						raise ValueError(child.get("message", f"Missing required member at {path}"))
				if not result or "absentIf" in child and all(match(item, child["absentIf"], key) for item in result):
					empty.extend(child.get("empty", ()))
					if "emptyInput" in child:
						inputs.append(child["emptyInput"])
				row = replace(row, child.get("target", path), result)
			if not match(row, rule.get("keep", {}), key) or any(not any(match(item, test, key) for item in array(row, path))
				for path, test in rule.get("keepWith", {}).items()):
				return MISSING
			if not retained(row):
				raise ValueError(f"Invalid retained row at {rule['path']}")
			for path, (convert, source) in rule.get("derive", {}).items():
				row = replace(row, path, conversions[convert](at(row, source)))
			for path, value in rule.get("assign", {}).items():
				row = replace(row, path, key if value == "$input" else value)
			return row
		return select

	def present(rule):
		if not isinstance(rule, str):
			return fields(rule)
		if rule.endswith(".length"):
			return lambda row: bool(array(row, rule[:-7]))
		return lambda row: not rule or (value := at(row, rule)) is not MISSING and bool(value)

	select = bind(contract)
	populations = {name: [(path, present(rule)) for path, rule in rules.items()]
		for name, rules in contract.get("populations", {}).items()}

	def check(key, data, source=""):
		if identity is not None and not valid(key):
			raise ValueError("Invalid read identity")
		if count := contract.get("count"):
			size, total = len(array(data, "rows")), data.get("count")
			if count == "complete" and (type(total) is not int or total > size):
				raise IncompleteList(f"{total} listed, {size} returned")
			if type(total) is not int or count == "single" and (total != size or size > 1) or count == "page" and total < size:
				raise ValueError(f"Invalid list count {total} for {size} rows")
			if count == "single" and not size:
				raise OutsideView("Missing requested record")
		if (subset := contract.get("subset")) and at(data, subset["rows"]) is not MISSING:
			owners = {}
			for item in array(data, subset["of"]):
				owner, value = at(item, subset["key"]), at(item, subset["value"])
				if not valid(owner) or not valid(value) or owner in owners:
					raise ValueError("Invalid or ambiguous owner")
				owners[owner] = value
			for item in array(data, subset["rows"]):
				owner, value = at(item, subset["key"]), at(item, subset["value"])
				if not valid(owner) or not valid(value) or owners.pop(owner, None) != value:
					raise ValueError("Unmatched or repeated member")
		empty, inputs = [], []
		document = select(data, None, key, empty, inputs)
		for name, tests in populations.items():
			if not any(test(row) for path, test in tests for row in array(document, path)):
				empty.append(name)
		return ViewDocument(document, source, tuple(empty), tuple(inputs))
	return check


def bindScope(rules):
	"""Refuse source records whose discriminator the mapping cannot safely select; a missing one reads as null."""
	guards = [(rule["type"], rule["member"], decode(rule["accept"]["check"]), rule["message"]) for rule in rules]

	def validate(state):
		instances, claims = state["instances"], state["claims"]
		for kind, member, shape, message in guards:
			values = {claim["s"]: claim.get("v") for claim in claims if claim.get("p") == member}
			for handle in sorted(key for key, item in instances.items() if item["type"] == kind):
				value = values.get(handle)
				if not errors(value, shape):
					continue
				text = "None" if value is None else f"'{value}'" if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
				raise ValueError(f"{handle}: {message.replace('{value}', text)}")
	return validate


def followReads(send, rules, reads, identity):
	"""Complete bounded pages or expand abbreviated members using the declared detail request."""
	def follow(request, *args, **kwargs):
		response = send(request, *args, **kwargs)
		rule = rules.get(request.get("path"))
		if not rule or response.get("status") != 200:
			return response
		doc, body = response["data"], request.get("body")
		key = rule["key"]
		if "detail" in rule:
			read = reads[rule["detail"]]
			data = []
			for row in array(doc, ""):
				members = array(row, rule["rows"])
				if not members or isinstance(members[0], list):
					data.append(row)
					continue
				value = at(row, key)
				if errors(value, identity) or at(row, rule["mirror"]) != value or not any(at(m, rule["member"]) == body for m in members):
					raise ValueError(rule["message"])
				detail = send(writeRequest(read.request(), {read.input.name: value}), *args, **kwargs)
				if detail["status"] != 200:
					return detail
				if at(detail["data"], key) != value:
					raise ValueError("Mismatched detail identity")
				data.append(detail["data"])
			return {**response, "data": data}
		if not isinstance(body, dict) or rule["when"] not in body:
			return response
		rows = list(array(doc, "rows"))
		seen = {at(row, key) for row in rows}
		for page in range(body[rule["page"]] + 1, rule["limit"]):
			if type(doc.get("count")) is not int or len(rows) >= doc["count"]:
				break
			more = send({**request, "body": {**body, rule["page"]: page}}, *args, **kwargs)
			if more.get("status") != 200:
				return more
			size = len(rows)
			for row in array(more["data"], "rows"):
				if at(row, key) not in seen:
					rows.append(row)
					seen.add(at(row, key))
			if len(rows) == size:
				break
		return {**response, "data": {**doc, "rows": rows}}
	return follow


# EOF
