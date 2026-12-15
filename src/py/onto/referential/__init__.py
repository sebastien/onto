"""Module: referential — spec-05 identity policy declarations and registry snapshots."""

from __future__ import annotations

from .registry import IdentityResolver, Registry, loadRegistry, printRegistry
from .model import Policy, Referential
from .parser import parseReferential
from .formatter import printReferential, referentialToJson
from .operations import Operator, formatReferential, loadReferential, referentialFromJson, referentialImplicit, referentialPolicy, validateReferential

ReferentialOperator = Operator

__all__ = [
	"IdentityResolver", "Registry", "loadRegistry", "printRegistry",
	"Policy", "Referential", "Operator", "ReferentialOperator", "parseReferential", "validateReferential", "loadReferential", "formatReferential",
	"printReferential", "referentialToJson", "referentialFromJson", "referentialPolicy", "referentialImplicit",
]

# EOF
