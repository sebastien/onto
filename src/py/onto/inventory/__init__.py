"""Module: inventory — spec-04 inventories, document field discovery, default bindings and OpenAPI drafts."""

from __future__ import annotations

from .model import CONTAINER_TYPES, FIELD_TYPES, Inventory, InventoryField
from .parser import parseInventory
from .formatter import printInventory
from .operations import defaultBinding, documentFields, inventoryFromDocuments, pascalCase
from .openapi import OpenApiDraft, draftFromOpenApi, inventoryFromOpenApi, printDraftNotes

__all__ = [
	"CONTAINER_TYPES", "FIELD_TYPES", "Inventory", "InventoryField",
	"parseInventory", "printInventory", "documentFields", "inventoryFromDocuments", "defaultBinding", "pascalCase",
	"OpenApiDraft", "draftFromOpenApi", "inventoryFromOpenApi", "printDraftNotes",
]

# EOF
