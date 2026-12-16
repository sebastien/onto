"""Module: ontology.overlay — apply reviewed schema interpretations before normalization (spec-03)."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import re

from ..text import Diagnostics, Loc, Source, annotation, isName, lastSegment, sourceLines, splitAnnotations, splitDoc
from .model import Attr, Decl, Model, Ontology, RE_USE
from .operations import KeyOntologies, validateOntology
from .parser import OntologyParseContext, bodyParser, parseAnn, parseAttribute, parseDeclaration, parseDirective, resolvePath


def amend(original: Attr | Decl, review: Attr | Decl) -> None:
	"""Retain omitted annotations and documentation."""
	original.ann = [(k, v) for k, v in original.ann if k not in dict(review.ann)] + review.ann
	if review.doc is not None:
		original.doc = review.doc


class Overlay:
	"""Collect all files before resolving refinements and moves."""

	def __init__(self, ontology: Ontology):
		self.result = deepcopy(ontology)
		self.result.ids = dict(ontology.ids or {})
		self.diag = Diagnostics()
		self.types: dict[str, Decl] = {}
		self.facets: dict[str, Decl] = {}
		self.refinements: list[tuple[str, str, Attr]] = []
		self.moves: list[tuple[Decl, str, Attr]] = []

	def read(self, source: Source) -> None:
		diag = self.diag
		lines = sourceLines(source)
		if "\r" in source.text:
			diag.error("syntax", "Line endings must be LF", Loc(source.name, 1))
		if not lines or lines[0].indent or lines[0].tabs or not re.match(r"@overlay\s", lines[0].text):
			diag.error("header", "File must start with @overlay", Loc(source.name, 1))
			return
		header = lines[0]
		ctx = OntologyParseContext(diag)
		review = Ontology()
		parseDirective(replace(header, text=header.text.replace("@overlay", "@ontology", 1)), 0, ctx, review, {})
		if review.namespace != self.result.namespace:
			diag.error("header", f"Expected @overlay {self.result.namespace}", header.loc)
		if dict(review.header).get("rev") != dict(self.result.header).get("rev"):
			diag.warn("overlay.rev", "Overlay rev differs from ontology rev", header.loc)
		facet = body = None
		tree = False
		for index, line in enumerate(lines[1:], 1):
			if line.tabs or line.indent and line.indent != 2 and not tree:
				diag.error("indent", "Expected two-space indentation", line.loc)
				continue
			if line.indent:
				if body:
					body(line)
				elif facet:
					text, doc = splitDoc(line.text)
					move, ann = splitAnnotations(text)
					old, sep, new = move.partition("=>")
					old, new = old.strip(), new.strip() if sep else old.strip()
					if not isName(old) or not isName(new):
						diag.error("syntax", f"Invalid move '{move}'", line.loc)
						continue
					self.moves.append((facet, old, Attr(new, ann=parseAnn(ann, ctx, line.loc), doc=doc, loc=line.loc)))
				else:
					diag.error("indent", "Unexpected body line", line.loc)
				continue
			facet = body = None
			tree = False
			if RE_USE.fullmatch(splitDoc(line.text)[0]):
				parseDirective(line, 1, ctx, self.result, {})
			elif match := re.fullmatch(r"@refine\s+([^\s.]+)\.([^\s]+)\s+(.+)", line.text):
				owner, path, value = match.groups()
				target = resolvePath(owner, ctx, line.loc)
				attr = parseAttribute(replace(line, text=f"Target {value}"), ctx)
				if not attr or not attr.type or attr.deps is not None:
					diag.error("syntax", "Expected an attribute type", line.loc)
				elif target:
					self.refinements.append((target, path, attr))
			else:
				decl = parseDeclaration(line, ctx)
				if not decl:
					continue
				if decl.kind == "type":
					if decl.path in self.types:
						diag.error("duplicate", f"Repeated type '{decl.path}'", line.loc)
					self.types[decl.path] = decl
					body = bodyParser(decl, ctx)
					tree = annotation(decl.ann, "hierarchical") is True
				elif decl.kind == "facet" and not decl.additionalSubjects:
					facet = self.facets.setdefault(decl.path, decl)
					if facet is not decl:
						conflict = any(dict(facet.ann).get(k, v) != v for k, v in decl.ann)
						if conflict or facet.subject != decl.subject or facet.doc and decl.doc and facet.doc != decl.doc:
							diag.error("collision", f"Conflicting blocks for '{decl.path}'", line.loc)
						amend(facet, decl)
				else:
					diag.error("syntax", "Expected a type, single-subject facet or @refine", line.loc)
				if facet and (index + 1 == len(lines) or not lines[index + 1].indent):
					diag.warn("overlay.empty", f"Empty facet block '{facet.path}'", line.loc)

	def apply(self) -> Ontology:
		result, ids, diag = self.result, self.result.ids, self.diag
		diag.check()
		original = {decl.path: decl for decl in result.decls}
		for path, decl in self.types.items():
			old = original.get(path)
			if old and old.kind != "type":
				diag.error("collision", f"Cannot replace {old.kind} '{path}' with a type", decl.loc)
				continue
			if old:
				amend(old, decl)
				decl.ann, decl.doc = old.ann, old.doc
				result.decls.remove(old)
			result.decls.append(decl)
			ids.setdefault(path, "(overlay)")
			for field in decl.fields or []:
				ids.setdefault(f"{path}.{field.name}", "(overlay)")
		model = Model(result)
		# Index actual declarations, never the synthetic attributes used for role lookup.
		targets = {}
		for decl in result.decls:
			owners = [decl.path] if decl.kind != "facet" else [
				f"{subject}.{lastSegment(decl.path)}" for subject in model.subjectsByFacet.get(decl.path, [])]
			for owner in owners:
				for attr in decl.fields or decl.attrs:
					targets[f"{owner}.{attr.name}"] = attr
		refined = set()
		for owner, path, review in self.refinements:
			key = f"{owner}.{path}"
			attr = targets.get(key)
			if not attr:
				diag.error("reference", f"Unknown refinement target '{key}'", review.loc)
			elif id(attr) in refined:
				diag.error("duplicate", f"Repeated refinement of '{key}'", review.loc)
			else:
				refined.add(id(attr))
				attr.type = review.type
				amend(attr, review)
		for path, facet in self.facets.items():
			subject = model.get(facet.subject)
			if model.get(path):
				diag.error("collision", f"Already declared: '{path}'", facet.loc)
			elif not subject or subject.kind != "entity":
				diag.error("reference", f"Unknown subject entity '{facet.subject}'", facet.loc)
			elif lastSegment(path) in model.ownNames(subject.path):
				diag.error("collision", f"Facet '{path}' shadows an attribute", facet.loc)
			result.decls.append(facet)
			ids[path] = "(overlay)"
		diag.check()
		moved = {}
		for facet, name, review in self.moves:
			owner = model.get(facet.subject)
			old = f"{owner.path}.{name}"
			attr = targets.get(old)
			if not attr or old in moved:
				diag.error("duplicate" if attr else "reference", f"Unknown or already moved attribute '{old}'", review.loc)
				continue
			moved[old] = f"{lastSegment(facet.path)}.{review.name}"
			owner.attrs.remove(attr)
			facet.attrs.append(attr)
			attr.name = review.name
			amend(attr, review)
		result.diagnostics.extend(diag.check())
		for key in list(ids):
			path, colon, value = key.partition(":")
			owner, dot, name = path.partition(".")
			if dot and owner in self.types and path not in targets:
				del ids[key]
				continue
			if colon and (path in self.types or path in targets):
				expr = self.types[path].definition if path in self.types else targets[path].type
				if not expr or value not in (expr.values or []):
					del ids[key]
					continue
			if path in moved:
				ids[f"{owner}.{moved[path]}{colon}{value}"] = ids.pop(key)

		def destination(owner: str, path: str) -> str | None:
			"""A reference may start at a subtype and continue into structure fields."""
			name, dot, rest = path.partition(".")
			for base in model.lineage(owner):
				if new := moved.get(f"{base}.{name}"):
					return new + dot + rest
			return None

		for decl in result.decls:
			types = [decl.definition]
			for attr in decl.fields or decl.attrs:
				types.append(attr.type)
				for dep in attr.deps or []:
					if dep.local:
						if decl.kind == "facet" and any(a.name == dep.local for a in decl.attrs) and decl.path not in self.facets:
							continue
						owner = decl.subject if decl.kind == "facet" else decl.path
						if new := destination(owner, dep.local):
							dep.local, dep.path, dep.attr = None, owner, new
					elif dep.attr:
						dep.attr = destination(dep.path, dep.attr) or dep.attr
			for expr in types:
				if expr and expr.range:
					expr = expr.range
				if expr and expr.attr:
					expr.attr = destination(expr.path, expr.attr) or expr.attr
		return result


def applyOverlay(ontology: Ontology, sources: list[Source], ontologies: KeyOntologies = ()) -> Ontology:
	"""Apply `sources` together and validate the result without changing `ontology`."""
	batch = Overlay(ontology)
	for source in sources:
		batch.read(source)
	return validateOntology(batch.apply(), ontologies)


# EOF
