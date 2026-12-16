# Ontology format

A compact text format for a conceptual model ("the Ontology"): types, entities,
facets, relations and views. It is designed to be communicated to agents in few
tokens, to diff cleanly, and to be generated from other schema sources. It
describes concepts, not storage, executable rules or validation logic.

Instance data uses the [observations format](spec-02-observations.md). Curated
facet assignments for imports use the [overlay format](spec-03-overlay.md).
Data moves between systems and ontologies through
[bindings and mappings](spec-04-mapping.md).

## Concepts

| Concept | Meaning |
| --- | --- |
| Domain | A declared top-level namespace segment grouping elements (Investing, Planning, ...). |
| Type | A named value type: scalar, vocabulary, structure or alias. Values have no identity. |
| Entity | A kind of identifiable thing. Instances are referenced by identity. |
| Specialisation | A subtype sharing its base's identity and inheriting its attributes and facets. |
| Facet | A perspective a domain contributes to an entity or association: a named group of attributes that applies to some instances, possibly only within a context. |
| Relation | An association between participants. Each instance has its own identity and may carry attributes (state). |
| Map | How the values of one vocabulary correspond to another's. |
| View | A selection of entities, facets, attributes and relations for a context (a profile). |
| Attribute | A property of an entity, facet, relation or structure: observed or derived. |

## Example

```text
@ontology Finance rev=2026-11-10 src=import card=? cards=assumed
@use Dimensions as D

// Types
D/AssetClass = Bond|Cash|Derivative|Equity|Fund|... -- Open: values are examples
D/InterestFrequency = Monthly|Quarterly|Biannually|Yearly {ordered}
D/Money/USD = Amount {cur=USD}

D/PersonName =
  FullName Text
  GivenNames Text
  Surname Text

D/RiskTolerance = Low|Medium|High {ordered}
Years = Duration {unit=Year}

// Entities and their facets
Account
  Number Text {key}
  Type Brokerage|Retirement|Savings

Company < Organisation                          -- An issuer of listed instruments
  Code Text {key}
  RegisteredName Text
  SuspensionStatus Active|Halted|Suspended

Household

Instrument                                      -- A tradable security
  AssetClass D/AssetClass
  Code Text
  Isin Text {key}
  Name Text

Bond of Instrument                              -- Fixed-income terms
  CouponRate Percent {scale=100}
  InterestFrequency D/InterestFrequency
  MaturityDate Date

Organisation < Party
Party

Person < Party                                  -- A natural person
  ~ Age Years <- $AsOf, DateOfBirth {rule=?}
  DateOfBirth Date
  Email Text {key}
  Name D/PersonName

Investing/Investor of Person                    -- Contributed by the Investing domain
  Horizon Years
  RiskTolerance D/RiskTolerance

// Relations
Company -issues/issuedBy-> Instrument 1:*

Directorship(Company, Director: Person) {kind=state}
  Type Executive|Independent|NonExecutive

Dividend(Instrument, Payer: Company) {kind=event}
  Amount D/Money/USD
  PayableDate Date

Household -hasMember/memberOf-> Person 1:*
  Role Adult|Dependant

Ownership(Account, Owner: Party) {kind=state}
  SharePercent Percent {scale=100}

Trade(Account, Counterparty: * Party, Instrument, Trader: + Person) {kind=event}
  Price D/Money/USD
  Quantity Number
  Side Buy|Sell

// Views
@view PortfolioReview                           -- What a portfolio review needs
  Household.hasMember
  Instrument[Bond]
  Ownership
  Person[Investor]
  Trade
```

## Lexical rules

- UTF-8, LF line endings. Trailing whitespace is insignificant; blank lines separate
  nothing and are ignored.
- Declarations start in column 0. Body lines are indented by exactly two spaces.
  Bodies have one level, except hierarchical vocabulary trees, whose indentation
  increases by two spaces per level.
- `//` to end of line is a comment and is discarded. A comment must be the whole
  line or be preceded by whitespace.
- ` -- text` at the end of a declaration or body line is a doc string attached to
  that element. Docs are kept in normal form and may be stripped when slicing.
  A doc ends at the end of the line; it cannot contain line breaks.
- **Names** match `[A-Za-z_][A-Za-z0-9_]*`. Types, entities, facets, relations,
  roles and attributes use PascalCase. Relation verbs use lowerCamel, so a verb
  never collides with an attribute or role. Naming policy beyond the grammar is
  out of scope.
- **Paths** are `/`-separated names: `Investing/Investor`. The final segment names
  the element; preceding segments are its namespace. Namespaces imply neither
  inheritance nor grouping of vocabularies.

## Directives

```text
@ontology <Namespace> {key=value ...}
@use <Namespace> as <Alias>
@domain <Name> [-- doc]
@map <Name> <From> -> <To> [{annotations}] [-- doc]
@view <Name>[(<argument>: <Entity>.<Attribute>)] [-- doc]
```

`@ontology` is required and comes first. Its arguments are `key=value` pairs
(without braces) that set file defaults:

| Key | Meaning | Default |
| --- | --- | --- |
| `rev` | Revision token of the ontology | none |
| `src` | Default provenance for declarations | none |
| `card` | Default attribute cardinality | `?` |
| `cards` | Evidence status of cardinalities: `stated`, `inferred`, `assumed` | `stated` |
| `rel` | Default binary relation counts (`L:R`) | `*:*` |
| `layering` | `declared`: the order of `@domain` lines is the dependency order of the domains ([layering](#layering)) | none |

An ontology may span several files with the same `@ontology` namespace and `rev`.
Their declarations are combined; duplicate declarations are errors. This keeps
large vocabularies or domain contributions in separate files.

`@use Namespace as Alias` lets `Alias/...` stand for `Namespace/...` in this file.
Aliases are file-local.

`@domain Name` declares a domain `Namespace/Name`. `Name` is a single name (no
`/`); the directive has no body. An element whose first path segment (relative to
its namespace) is a declared domain belongs to that domain.

### Layering

With `@ontology ... layering=declared`, domains are declared from the most
generic to the most specific, and an element refers only to its own domain and
the domains declared before it:

```text
@ontology Finance layering=declared
@domain Party
@domain Lending

Party/Person
Lending/Loan
  Borrower Party/Person                         -- Allowed: Party is declared before Lending
Party/Person -owes-> Lending/Loan               -- Allowed: contributed by Lending, the later end
```

- References are the types of attributes and fields, derived inputs, bases,
  facet subjects, `ctx`, `context` and `extends` annotations, relation participants, and
  the vocabularies a map connects. Vocabulary values (including hierarchical
  paths that happen to name a domain), map line values and docs are not
  references. Views are exempt: they slice the ontology across domains.
- A binary relation belongs to the latest of its two ends and its `context`,
  whatever its `S.verb.T` path starts with: a domain adds relations from earlier
  concepts to its own. Other elements belong to the domain of their path.
- Elements outside any declared domain, and references to them, are not
  checked.
- All `@domain` lines are in one file, so that their order is unambiguous. The
  [`Meta` domain](#meta-domain) is generated, refers to no other domain, and
  ranks first wherever it is declared.
- Normal form keeps the domains in their declared order.

A reference to a later domain is an error (`layering`). The header applies to
every file of the ontology, like the other defaults.

### Name resolution

A name in type, subject, base or participant position resolves, in order:

1. Built-in type names (reserved; cannot be declared).
2. Paths whose first segment is a `@use` alias: `D/Money/USD` means
   `Dimensions/Money/USD`.
3. Otherwise, paths relative to the `@ontology` namespace: `Person` means
   `Finance/Person`, `Investing/Investor` means `Finance/Investing/Investor`.

Declarations use the same rule. To refer to another namespace, declare a `@use`
alias for it (`@use Dimensions as Dimensions` is valid). There is no search
through other namespaces; an unresolved name is an error.

## Declarations

| Form | Declares |
| --- | --- |
| `T = Builtin {qualifiers}` | Scalar type |
| `T = Range<E>` | [Range](#ranges) of an orderable type |
| `T = OtherType {qualifiers}` | Alias: same values, its own meaning; qualifiers inherited |
| `T = Entity` | Reference type: a reference to an instance, not a copy |
| `T = A\|B\|C` | Closed vocabulary |
| `T = A\|B\|...` | Open vocabulary: values are examples, others are allowed |
| `T = A/B\|A/C {hierarchical}` | Hierarchical vocabulary; also accepts an indented tree body |
| `T = ...` | Categorical with unknown vocabulary |
| `T =` + body | Structure: named fields, no identity of its own |
| `T =` (no body) | Type with unspecified detail |
| `E` / `E < Base` + optional body | Entity / specialisation |
| `F of E, ...` + optional body | Facet `F` of one or more entities or associations |
| `R(Role: [card] Type, ...)` + optional body | Relation |
| `S -verb[/inverse]-> T [L:R]` + optional body | Binary relation (shorthand) |
| `@domain D` | Domain |
| `@map M From -> To` + body | Value map between two vocabularies |
| `@view V` + body | View |

Any declaration line may end with `{annotations}` and then ` -- doc`.

Every declared path is unique across domains, types, entities, facets, relations,
maps and views.
Cycles in aliases or specialisation are errors.

### Built-in types

`Text`, `Integer`, `Number`, `Boolean`, `Date`, `DateTime`, `Duration`, `Amount`,
`Percent`.

- `Amount` is a monetary amount; its currency is a qualifier.
- `Percent` is numeric; its scale (`1` for `0..1`, `100` for `0..100`) is a qualifier.
- `Duration` is an elapsed length; its unit is a qualifier.
- `Years`, `Months`, `Days` are not built in; declare them, e.g. `Years = Duration {unit=Year}`.

### Ranges

`Range<T>` is a band of values of `T`, with a low and a high bound. It is a type
expression, usable wherever a type is: `Age Range<Years>`, or named,
`Money/Range = Range<Money>`.

- `T` is orderable: `Integer`, `Number`, `Amount`, `Percent`, `Date`,
  `DateTime`, `Duration`, a type based on one of them, or a flat `{ordered}`
  vocabulary. Ranges do not nest, and `T` is not written in place (`Range<A|B>`).
- Qualifiers of `T`, of the range's aliases and of its uses apply to both bounds:
  a range has one currency, unit and period.
- On a single-valued range attribute `Attr`, `Attr.Low` and `Attr.High`
  address optional scalar bounds of type `T`. These paths also work through
  aliases, facets and structures. A collection of ranges has no single pair
  of bounds.
- Values are written as in `valid=`: `low..high`, `low..` (no high bound),
  `..high` (no low bound); a single value `v` is the range `v..v`. Bounds are
  inclusive, and `low <= high` (in declared order for a vocabulary), except
  between durations without a known unit.
- `Range` is not a declarable name pattern: `Range<...>` is only read as a range.

### Vocabularies

- Values are names, or value paths with `{hierarchical}` (see below).
  `A|B` is exhaustive; a trailing `|...` makes it open.
- A single-value vocabulary starts with `|` (`|TrialPeriod`), so it is not read
  as a type name. Spaces around `|` are allowed when parsing; normal form has none.
- Values are sorted in normal form unless the type is annotated `{ordered}`
  (e.g. bands), in which case declaration order is meaningful and kept.
- A vocabulary may be declared inline as an attribute type
  (`Side Buy|Sell`). It then has no path of its own; declare a
  named type when it is shared or needs annotations.

#### Hierarchical vocabularies (taxonomies)

`{hierarchical}` gives vocabulary values a parent–child hierarchy. It does not
change the namespace meaning of declaration paths. These declarations are
equivalent:

```text
Category = Food/Fruit/Apple|Food/Fruit/Pear|Food/Vegetables|Clothing/Shirts {hierarchical}
```

```text
Category = {hierarchical}
  Food
    Fruit
      Apple
      Pear
    Vegetables
  Clothing
    Shirts
```

- A value is a `/`-separated sequence of names. Its full path identifies it
  within the vocabulary; `Food/Fruit/Apple` is not a reference to a declaration.
  Empty segments, leading or trailing `/` and non-name segments are invalid.
  Without `{hierarchical}`, vocabulary values remain single names.
- Each proper path prefix is an ancestor and an allowed value. Compact paths
  infer missing ancestors: `Food/Fruit/Apple` also declares `Food` and
  `Food/Fruit`. Intermediate nodes can be selected just like leaves.
- A tree body starts at two spaces. Each line contains one name; each deeper
  level adds exactly two spaces and appends that name to its parent's path.
  Indentation may not skip a level. Duplicate full paths in the tree are errors;
  the same name under different parents is allowed.
- A declaration uses either compact values or a tree body, never both. A body
  requires an explicit `{hierarchical}` flag and at least one node. This
  distinguishes it from a structure. Multiline vocabularies are named types;
  inline attribute vocabularies may use compact paths with `{hierarchical}`.
  A compact single-value vocabulary keeps the leading `|` rule:
  `Category = |Food/Fruit/Apple {hierarchical}`.
- A trailing `|...` makes the compact form open. In a tree, a final `...` line
  at two spaces does the same; it is not a node and cannot occur deeper.
  Open vocabularies accept other well-formed value paths, including new roots;
  observing one does not extend the declared vocabulary.
- Each node has at most one parent. Multiple roots are allowed; multiple
  parents require an explicit entity-and-relation model instead.
- Values match exactly. The hierarchy describes ancestry, not automatic
  ancestor observations, descendant matching or aggregation.
- Aliases retain the vocabulary's hierarchy, openness and ordering.

#### Extensions

A later domain may add values to an open vocabulary of an earlier one. The
values are declared as a vocabulary of the contributing domain, naming the
vocabulary it extends:

```text
Finance/Income/Measure = Gross|Net|...          -- Generic income measures
Nz/IncomeMeasure = Paye|Esct {extends=Finance/Income/Measure} -- NZ income measures
```

- `{extends=T}` goes on a named vocabulary; `T` resolves like any name and
  must be an open vocabulary (`|...`), directly or through aliases. A closed
  vocabulary stays closed. The extension is not open and is not itself
  extended.
- The values of `T`, wherever it is used (attributes, aliases, maps,
  observations, `onto meta`), are its own followed by those of its extensions,
  taken in path order. The extension is also a vocabulary of its own, with only
  its values.
- Each value an extension states must be new to `T` and to its other
  extensions (`extends`).
- `{ordered}` vocabularies: extension values come after the declared ones.
- Hierarchical vocabularies take hierarchical extensions, and flat ones flat
  ones. An extension may add children under an existing value by repeating the
  ancestor path: `Investment` then `  KiwiSaver` under it adds
  `Investment/KiwiSaver`. Repeated ancestors are not new values.
- The extension belongs to its own domain, and `extends` is a reference: under
  [layering](#layering), `T` is in the same or an earlier domain.
- Text and JSON keep the extension as written; the merge is a reading of the
  ontology, never written back.

### Structures

```text
D/PersonName =
  FullName Text
  GivenNames Text
  Surname Text
```

Fields use attribute syntax. Namespace children are not fields: `D/PersonName/X`
is a separate type, unrelated to the structure.

#### Keyed structures

```text
Society/Phone/Use = Mobile|Home|Work|...
Society/Phone =
  1 Use Society/Phone/Use {key}
  1 Number Core/PhoneNumber

Society/Person
  * Phones Society/Phone
```

A structure whose values are several per instance (a multi-valued attribute)
names each **element** by its `{key}` field: a person's mobile phone is
`Phones[Mobile]`, its number `Phones[Mobile].Number`. The key field's vocabulary
is the managed list of keys (`Primary`, `Secondary`, `Home`, `Work`, ...): a
closed one fixes them, an open one admits others.

- A structure has at most one `{key}` field; it is required (`1`), observed and
  typed by a vocabulary. On a structure field, `{key}` has this meaning only.
- A multi-valued attribute of a keyed structure holds at most one element per
  key: each element is its fields' values under that key. The key field's value
  is the key, so it is never stated on its own.
- A multi-valued attribute of a structure without a key field cannot tell its
  elements apart: `check` warns, unless the attribute is marked
  `{check=unkeyed}`, a deliberate exception such as a source's shape kept as it
  is (a list of recipients, keyed by nothing the source names).
- Elements are addressed in observations (`h.Phones[Mobile].Number 021…`,
  [spec-02](spec-02-observations.md#statements)), and in binding and mapping
  lines and paths (`Phones[Mobile].Number <- MobilePhone`,
  [spec-04](spec-04-mapping.md#expressions)). Ontology paths (views, exclusions,
  coverage) name the field without a key: `Person.Phones.Number`.

### Entities and specialisations

`E < Base` declares a subtype that shares the base's identity: an instance of `E`
is an instance of `Base`. It inherits attributes and facets and may add its own.
It must not redeclare an inherited attribute name. Single inheritance only.

An entity's own body should hold its core, identity-level attributes. Contextual
attributes belong in facets.

### Facets

`F of E` declares a facet: a group of attributes that a domain contributes to
entity or association `E`, applicable to some of its instances. A facet:

- shares its subject's identity; it is not a separate instance;
- lists one or more distinct subjects. Each is an entity including its
  specialisations, or an association. Binary relations have no facets.
- may live in any namespace, which records the contributing domain;
- is addressed on its subject by the last segment of its path. That segment must
  be unique among the subject's facets (including inherited ones) and must not
  equal one of the subject's attribute names (or, for an association, its roles).

Facet attributes are always addressed through the facet:
`Person.Investor.RiskTolerance`, `Income.IncomeTreatment.IsIncluded`. Two
facets may therefore declare attributes with the same name.

#### Shared subjects

`Subject of Party, Account {extensible}` declares a shared facet.
`FilingSubject of Case {extends=Subject}` in another domain adds an eligible
subject. Only an explicitly extensible facet accepts additions. An extension
contributes subjects only. The original facet supplies its name, fields and
conditions for every subject. JSON retains the first `subject` and lists any
remaining paths in `additionalSubjects`.

A facet can type a reference, association participant or either end of a
binary relation. The handle retains its concrete type, which must be an
eligible subject. A reference typed by a facet implies the facet on its
target, by the referencing claim's source and over its validity; no facet
claim is needed. The implied facet is not written as a claim: it is checked,
and the facet's [conditions](#conditional-facets) apply to it as to a facet
claim, so a value or a participant the same source states against them is an
error, while one another source states is not. Resolve inverse verbs on all
eligible subjects and check verb ambiguity across their combined lineages,
including extensions. A view can still select one concrete endpoint family.
A shared or extensible facet's generated history relation starts at the facet.

#### Conditional facets

```onto
Cna/CnaSection
  1 Advice Advice/AdviceApplication {key}
  1 Section Cna/Section {key}

Cna/GoalsSection of Cna/CnaSection {when=Section:Goals}
  Notes Text
```

`{when=Attr:Value}` on a facet makes it **conditional**: it applies only to
subject instances whose `Attr` has value `Value`. One record kind with variants
chosen by a value (a section, a document type, a discriminator) is one entity
with a conditional facet per variant.

- `Attr` is a single-valued, observed attribute of the subject (or a field of
  one of its structures) whose type is a built-in or a vocabulary; `Value` is a
  value of that type, as the [observations encoding](spec-02-observations.md#values)
  spells it (`true`, `Goals`, `12`).
- The condition does not make the facet apply: the facet's applicability is
  still observed.
- In observations, one source claiming the facet (its applicability or one of
  its attributes) on a subject for which it states another value of `Attr`,
  over overlapping `valid=` periods, is an error (`when`). `null` and `?` are not
  values. Different sources disagreeing are reconciled as usual.

For an association role, `{when=Position:Property/Property}` tests the
participant's type. The role name distinguishes this from an attribute
test. The type must be compatible with the role's declared type. Join
conditions with `&` for conjunction, as in
`{when=Asset:House&Owner:Person}`. Check every known member of a collection
role. An incompatible participant invalidates the claim even when another
role is unknown. A missing participant or an unspecialised base defers that
check until type information is available, including after identity joins.

#### Contextual facets

```text
Income(Payer: Party, Recipient: + Person)
  Amount D/Money/USD

Planning/Scenario                               -- A what-if projection of a household's finances
  Name Text

Planning/IncomeTreatment of Income {ctx=Planning/Scenario}
  IsIncluded Boolean
  ShadingPercent Percent {scale=100}
```

`{ctx=C}` on a facet makes it **contextual**: its applicability and attribute
values hold only within an instance of `C`, not of the subject as a whole. A
salary is counted in a household's base scenario and may be excluded in an
early-retirement scenario. `C` resolves like any name and must denote an entity or an
association. Every observation of the facet (applicability or attribute value)
names the context instance ([spec-02](spec-02-observations.md#contexts)).

A contextual facet models a judgement about its subject made in a context; it is
not a link to the context. Its attributes follow the same rules as other facet
attributes.

### Relations

```text
Trade(Account, Counterparty: * Party, Instrument, Trader: + Person) {kind=event}
  Price D/Money/USD
```

- Participants are `Role: [card] Type`. The role is optional and defaults to the
  type's last segment; roles must be unique within the relation. `Type` is an
  entity or another n-ary relation (an **association**: it has identity, so it
  can be a participant, a binary relation's subject or object, or an attribute
  type). Binary relations cannot be participants.
- Participant cardinality (`1`, `?`, `+`, `*`; default `1`) counts participants
  **per relation instance**: a trade on a joint account may have several traders.
- A relation needs at least two participant slots.
- Relation instances have **their own identity**: two trades of the same
  instrument by the same traders are two instances, each with its own attributes.
  Evidence for an instance (contract notes, statements) is linked through
  participants or reference attributes.
- Roles and relation attributes share one namespace and must not collide.
- `{kind=event}`: an instance happens at a point in time. `{kind=state}`: an
  instance holds over an interval. When an instance happens or holds is carried
  by observations (`valid=`), not by an implicit attribute. Without `kind`, the
  temporal reading is unspecified.
- Participation counts (how many instances a given participant may be in) are not
  expressed for n-ary relations in this version; record them with `check=`.

### Binary shorthand

```text
Household -hasMember/memberOf-> Person 1:*
  Role Adult|Dependant
```

- Declares a binary relation identified by its subject, verb and object, with path
  `Household.hasMember.Person` (`S.verb.T`). Its roles are the participants' type
  names; when both participants have the same type, they are `Subject` and `Object`.
- A verb may be shared by several relations from the same subject when their
  object types differ (`Party -holds-> Account`, `Party -holds-> Instrument`). Reading
  a verb from an entity (forward from `S`, or `inverse` from `T`) must identify one
  relation for any compatible object type: two relations with the same verb clash
  when both their source types and their target types are related by
  specialisation. Inherited relations count.
- `S -verb/verb-> S` (same verb, inverse and type) declares a **symmetric**
  relation: `a verb b` and `b verb a` are the same association.
- `L:R` gives participation counts: `L` is how many `S` each `T` relates to, `R`
  is how many `T` each `S` relates to. Each side is `?`, `1`, `*` or `+`. The
  example says a person is in at most one household, a household has many members.
  Omitted, `@ontology rel=` applies.
- Annotations go after `L:R`: `S -verb-> T 1:* {kind=state}`.
- `{part}` makes the relation a **composition**: each object is a part of its
  subject and goes with it, as an arm goes with its body. What a part relates
  to otherwise, as what an arm carries, does not. A part has one whole, so `L`
  is `1` or `?`: `Body -hasArm/isArmOf-> Arm 1:* {part}`. A rooted view reaches
  the parts and wholes of what it reaches ([rooted retrieval](spec-06-hexa.md#rooted-retrieval)).
- `{context=R}` names an n-ary relation (the association) whose instances carry
  the link's state and other roles. It resolves like any name and must denote an
  n-ary relation. `subjectRole` and `objectRole` select the context's roles that
  hold the subject and the object:
  `Person -directs/directedBy-> Company {context=Directorship, subjectRole=Director, objectRole=Company}`.
  Selectors name roles of the context, compatible with each endpoint through
  specialisation. When both select the same role, it must have cardinality `+`
  or `*`.

### Maps

```text
@map Budget/FreqToBasis D/Freq -> D/Basis {rule=x26} -- Pay frequency to budget basis
  Fortnightly broader Monthly                   -- approximate
  Monthly exact Monthly
```

- `From` and `To` are declared vocabulary types (directly or through aliases).
- Body lines are `FromValue match ToValue [-- doc]`, with `match` one of `exact`
  (equivalent), `broader`, `narrower`, `related` (SKOS), read "To is *match*
  than From". Values must be listed in their vocabularies (open ones included).
  A `(From, To)` pair appears once.
  For hierarchical vocabularies, use full value paths; inferred ancestors count
  as declared values. Map lines do not implicitly apply to descendants.
- A value may have several counterparts (`Both narrower Insurance` and
  `Both narrower Lending`), or none: `- FromValue [-- doc]` records that it
  deliberately has no counterpart, and the value then has no other line. A map
  with either is **set-valued** by default and gives sets
  ([spec-04](spec-04-mapping.md#mappings)).
- A map declared with the flag `{single}` permits at most one counterpart
  per source value. An explicit exclusion (`- FromValue`) supplies no value.
  Reject multiple counterparts and any value attached to the flag.
- Annotations: `single`, `rule` (e.g. a scalar conversion token), `status`, `src`, `check`.
- In [mappings](spec-04-mapping.md#mappings), a map is also a function from
  `From` values to `To` values.

## Attributes

Body lines of entities, facets, relations and structures:

```text
[card] [~] Name [Type] [<- dependencies] [{annotations}] [-- doc]
```

| Cardinality | Meaning (values per owner instance) |
| --- | --- |
| `1` | Exactly one |
| `?` | Zero or one |
| `+` | One or more |
| `*` | Zero or more |

- Cardinality is written only when it differs from `@ontology card=`.
- `Type` is a built-in, declared type, inline vocabulary, entity or association
  (a reference), or `Owner.Attr` / `Owner.Facet.Attr` (reuse that attribute's type, not a link).
  An omitted type is unspecified.
- `~` marks a derived attribute. It requires `<-` followed by inputs:
  `<- A, B` (exhaustive), `<- A, ...` (incomplete), `<- ...` (unknown). Inputs are
  local attribute names, `Owner.Attr` paths or `$Input` context inputs supplied at
  evaluation time. Dependencies never imply a formula.
- Attributes are unique by name within their owner; in a facet, within the facet.

### Exclusive groups

Attributes or structure fields of one declaration that share `{one=G}` are
alternatives: at most one of them has a value.

```text
Benefit =
  Amount D/Money/USD {one=Value}                -- A lump sum
  PeriodicAmount D/Money/USD {period=Month, one=Value}
```

- A group has at least two members, none required (`1`, `+`) or derived. A
  value is still optional: a group with no value is allowed.
- In observations, one source stating values for two members of a group on the
  same subject (and the same structured attribute) over overlapping `valid=`
  periods is an error (`one`). `null` and `?` are not values. Different sources
  disagreeing are reconciled as usual.

### History

A status or stage whose past values matter is flagged `{history}`. The flag
generates, for attribute `Attr` of `Owner`, a change concept and the relation to
it:

```text
Policy {layer=Holding}
  Status Policy/Status {history}

// generated, never written:
Policy/StatusChange {layer=Holding}             -- Policy reaching a value of Status
  1 Status Policy/Status
  OccurredDate Date                             -- When the value was reached
  Reason Text                                   -- Why, as stated
Policy -hasChange/isChangeOf-> Policy/StatusChange 1:*
```

- The attribute keeps the current value; each `Owner/AttrChange` is one value
  reached, with when and why. Observations use the generated concept and
  relation like declared ones, and `onto meta` describes them.
- The owner is an entity, a facet or an association. A facet's change concept
  is under the facet's path and the relation starts from the facet's subject.
  The change concept takes the owner's `layer`, or its subject's for a facet.
- The attribute is single-valued and not derived.
- Declaring the generated concept is an error: the flag is the only source.
  A history that needs more than a date and a reason is declared by hand,
  without the flag.
- Normal form and JSON keep the flag only; the generated declarations are
  derived again when the ontology is loaded.

## Annotations

`{key=value, flag, ...}`. Values are unquoted tokens (no whitespace, `{}`, `,`,
`=`), numbers or `?` (unknown). A bare token is a flag. Free text goes in docs.
Keys, in normal-form order:

| Key | Applies to | Meaning |
| --- | --- | --- |
| `key` | attribute | Used for entity resolution (matching records to an instance). Not uniqueness, not requiredness. |
| `id` | attribute | How far a value identifies its subject: `key`, `narrow`, `broad`, `none`. `key` is the flag's meaning |
| `privacy` | attribute | Who may see values: audience names joined by `+` (e.g. `Owner+Household`). The audiences are not fixed by the format; normal form sorts them |
| `default` | attribute | The value assumed when none is observed (e.g. `Currency Currency {default=NZD}`). On a closed vocabulary it must be one of its values. Not allowed on derived attributes |
| `kind` | relation | `event` or `state` |
| `part` | binary relation | Flag: each object is a part of its subject, a [composition](#binary-shorthand) |
| `layer` | entity, relation | A name classifying the element across domains (e.g. `Party`, `Holding`, `Evidence`). The layers are not fixed by the format |
| `context` | binary relation | The n-ary relation carrying the link's state; written shortest, stored as a full path |
| `subjectRole`, `objectRole` | context-backed binary relation | Role names on the context selecting the subject and object |
| `ctx` | facet | Entity or association whose instances the facet's values hold within ([contextual facets](#contextual-facets)); written shortest, stored as a full path |
| `when` | facet | `Attr:Value` or `Role:Type`, joined by `&` for conjunction ([conditional facets](#conditional-facets)); a role's type written shortest, stored as a full path |
| `extensible` | facet | Allows additional subjects via facet extensions |
| `extends` | facet or named vocabulary | Extensible facet receiving subjects, or open vocabulary whose values this one adds to ([extensions](#extensions)); written shortest, stored as a full path |
| `ordered` | vocabulary | Value order is meaningful |
| `hierarchical` | vocabulary | Values are taxonomy paths; prefixes are ancestors |
| `cur` | type, attribute | Currency code, `?`, or `?:V` to take it per value from vocabulary `V` |
| `unit` | type, attribute | Unit, `?`, or `?:V` |
| `period` | type, attribute | Reporting/payment basis (`Month`, `Year`, ...), `?`, or `?:V` |
| `precision` | Date type or attribute | `Year`, `Month`, `Day` or `?` inferred from each value. Unqualified dates require a day. |
| `scale` | type, attribute | Percent scale `1` or `100`, or `?` |
| `status` | any | `stated`, `inferred`, `assumed` |
| `cards` | attribute | Evidence status of this attribute's cardinality, overriding `@ontology cards=` |
| `history` | attribute | Flag: each value reached is dated; generates a change concept ([history](#history)) |
| `one` | attribute | Name of an exclusive group: attributes or fields of one declaration sharing it hold at most one value ([exclusive groups](#exclusive-groups)) |
| `deps` | derived attribute | `candidate`: dependencies are proposed, not confirmed |
| `single` | map | At most one counterpart, even with explicit exclusions |
| `rule` | derived attribute | Rule reference token, or `?`; a `Library/Function` path (or `Alias/Function` through `@use`) names a function of a [spec-04 library](spec-04-mapping.md#rules), checked when the library is loaded |
| `src` | any | Provenance; overrides the inherited value |
| `check` | any | Token naming an open question |
| `elided` | vocabulary | A slice omitted this many values |
| `page` | rooted view, population line | A list view's default page size; a population read that many instances at a time ([rooted views](#rooted-views)) |
| `max` | rooted view | The largest page a list view's queries may ask for ([rooted views](#rooted-views)) |

**Measurement qualifiers** (`cur`, `unit`, `period`, `scale`, `precision`) belong on type
declarations and are inherited through aliases and uses. A use may fill a `?` but
must not contradict a fixed value. Qualifiers do not cascade into structure fields.

`cur`, `unit` and `period` may also be `?:V`: left to each value, like `?`, and
taken from `V`, a flat vocabulary resolved like any name. Every fixed value of
that qualifier on the type, its aliases, its uses and observed values must then be
a value of `V` (unless `V` is open). The nearest `?:V` applies; it is a reference
for [layering](#layering) and is stored as a full path.

```text
Currency = EUR|NZD|USD                          -- ISO 4217 codes
Money = Amount {cur=?:Currency}                 -- An amount in any listed currency
Price Money                                     -- An observed `12 {cur=NZ}` is an error
```

**Provenance** `src` inherits ontology → declaration → attribute. `cards`
defaults to `@ontology cards=`. Other annotations are local.

`card` always means a cardinality (`@ontology card=`); the evidence for a
cardinality is `cards`, in the header and on attributes alike.

## Views

```text
@view IssuerProfile                             -- What an issuer summary needs
  Company.Code
  Company.issues
  Directorship
  Dividend
  Instrument[Bond]
```

Body lines select:

| Line | Selects |
| --- | --- |
| `E` | Entity `E` and its own attributes |
| `E[F1, F2]` | Entity `E`, its own attributes and the listed facets |
| `E[*]` | Entity `E` with all facets |
| `E.Attr` / `E.F.Attr` | A single attribute (and its owner, without other attributes) |
| `R` | A relation, its participants' entities (identity only) and its attributes |
| `R[F]` / `R.F.Attr` | An association with the listed facets / one facet attribute |
| `S.verb` / `S.verb.T` | All binary relations from `S` with that verb / the one to `T` |
| `V` (another flat view) | Everything that view selects |

Types used by selected elements, and the `ctx` of selected facets, are included
implicitly. Views are used to slice
the ontology for agents, to check whether observations cover a profile, and to
express extraction requests.

### Rooted views

A view with an input selects instance populations relative to one seed.
A flat view cannot include a rooted view because it provides no seed.

```text
@use Directory as D
@view BranchDirectory(branchId: D/Registers/Branch.Number)
  branch: Branch
  patrons: Person = branch -> hasPatron through visits
  staff: Person = branch -> employs
  branch.Name
  patrons.Name
  staff.Name
  ? visits.Active
```

- `argument: Entity.Attribute` names the key the caller supplies. The owner is
  resolved using this file's `@use` aliases. Its attribute must be marked
  `{key}` and single-valued, with a text, numeric (`Integer` or `Number`) or
  vocabulary type. The parameter inherits that type, including through type
  aliases. Neither a bare argument name nor a scalar type identifies a key.
  Here `branchId` is a `Directory/Registers/Branch.Number`.
- The first population declares the **target** of the seed. It need not have
  the source key attribute: a mapping must establish a correspondence from
  the source owner to that target (or a specialization) before execution.
  Subsequent `alias: Type = parent -> member` lines
  traverse a binary verb or reference-valued attribute/association role.
  `<-` follows it backwards: `notes: Note = person <- concerns` follows
  `Note.concerns`. Both ends must be type-compatible; the reached type can
  narrow a supertype or disambiguate an overloaded verb. Parents precede
  children; aliases are distinct and local to the view.
- `through alias` uses the binary relation's `context`, `subjectRole` and
  `objectRole`. Both endpoints must be proved by the **same** association
  handle, and the role claims must overlap in validity. Its alias can be used
  in projections or further traversals.
- A link of a relation with a `context` is one fact, whether a relation claim
  or an instance of the association with both selected roles states it:
  without `through`, `branch -> hasPatron` (and `branch.hasPatron`) reaches a
  patron a visit names as well as one a `hasPatron` claim states. `through`
  reaches only the links an association states, since a relation claim has no
  association to bind. When both selectors name one role, only relation claims
  state the link. A link inferred from role claims is valid only during their
  overlap, whether or not the traversal uses `through`.
- Append `where member=value` to filter the reached handle. `true`/`false`,
  vocabulary values and single-token text test a scalar. `@ancestor` tests a
  reference against an already-bound ancestor on **this** path. Missing or
  conflicting evidence cannot satisfy a filter.
- `alias.member` projects an attribute, structured field or directed link;
  `alias.verb: TargetType` disambiguates a projected link. A leading `?`
  makes a projection selectable but off by default. The view needs at least
  one default projection. Selecting a link that has a forward filtered
  population under its subject also requires that population's object test.
- A member of a [contextual facet](#contextual-facets) (`F of E {ctx=C}`),
  projected, filtered on or followed, holds within the nearest population of
  type `C` bound before its subject on the subject's path: its values are those
  stated within that population's instance. With `incomes: Income = scenarios
  -> considers`, `incomes.IncomeTreatment.IsIncluded` is each scenario's own
  treatment of the income. A view whose path binds no population of type `C`
  before the subject is invalid. Facts and retrieved claims keep their `ctx`.
- A view retrieves what its populations reach and the parts and wholes of
  those ([compositions](#binary-shorthand)). An ordinary link leads it nowhere it
  does not follow: with `staff: Person = branch -> employs`, the other branches
  employing that staff are not read ([rooted retrieval](spec-06-hexa.md#rooted-retrieval)).
- A parameter written `* Entity.Attribute` makes a **list view**:
  `@view ClientList(contactIds: * CRM/Contact.Id)`. `*` marks many, as in
  cardinalities. The parameter is every key a query selects, rather than one
  the caller supplies, and each key seeds the populations as one row
  ([sessions](spec-09-sessions.md#list-views)).
- Views hint their limits as annotations
  ([limits and pages](spec-09-sessions.md#limits-and-pages)):
  - on a list view, `page=N` is its queries' default page size, and `max=N` the
    largest page they may ask for;
  - on a population line, after any `where` filter, `page=N` reads the
    population `N` instances at a time:
    `checks: IdentityCheck = client <- Person {page=10}`.

  Both are positive integers, and `page` is no larger than `max`. The JSON
  form keeps them as annotations of the view and of its populations, and marks
  a list view's `input` with `"many": true`.
- A file can name its target modules with ordinary `@use` aliases, e.g.
  `@use Library/People as People` for `People/Person`. An external source
  ontology used to validate a parameter stays separate from the target
  declarations. The CLI discovers it; `loadOntology(..., ontologies=[source])`
  and `ontologyFromJson(..., ontologies=[source])` accept it explicitly.
- Text and `onto.ontology/1` JSON preserve declaration order. The JSON form
  adds `input` (here `{"name":"branchId","path":"Directory/Registers/Branch","attr":"Number"}`),
  ordered `populations` (`name`, `type`, and optional traversal
  members), and projected `lines` (`population`, `member`, optional `target`
  and `optional: true`). Plain `@view Name` keeps its existing meaning.

See [rooted retrieval](spec-06-hexa.md#rooted-retrieval) for evaluation against
mapped observations and the output contract.

## Normal form

The formatter produces one canonical text per ontology; formatting it again
changes nothing. Diffs compare normal forms.

1. `@ontology`, then `@use` lines sorted by alias.
2. Domains, sorted by path; in declared order under `layering=declared`.
3. Types.
4. Entities; each followed by its facets.
5. Relations (binary shorthand sorts by its `S.verb.T` path); each association
   followed by its facets.
6. Maps (lines sorted by `From` value, then `To` value).
7. Views.

Within declarations:

- Sorting uses fully resolved paths (`Dimensions/...` before `Finance/Years`),
  while names are written in their shortest form: relative to `@ontology` when
  possible, otherwise through a `@use` alias, otherwise fully qualified.
- Attributes and flat view lines are sorted by name. Rooted views retain
  population and projection order. Flat vocabulary values are sorted
  unless `{ordered}` (on the type, or on the attribute for an inline vocabulary).
  Dependencies are sorted as written, `$Inputs` first and `...` last. Relation
  association participants sort by role name (their order is non-semantic);
  binary endpoints keep subject/object order.
- Cardinality equal to the default is omitted. Annotation keys follow the table
  order above; flags follow the same order.
- Tokens are separated by single spaces. A doc's ` -- ` starts at column 48
  (counting from 0, indentation included), padding the code with spaces, or one
  space after code that reaches column 47. Sections are separated by one blank line.
  Within a section, a declaration with a body is surrounded by one blank line;
  consecutive bodiless declarations are adjacent.
- Comments are dropped; docs are kept.
- A type is written as declared (inline vocabularies stay inline).
- Named hierarchical vocabularies are always written as indented trees, with
  every inferred ancestor explicit. Roots and siblings are sorted by name,
  unless `{ordered}`, then their first-appearance order is kept. In compact
  input, ancestors first appear with their first descendant. Parents precede
  their children (depth-first traversal). An open tree ends with `...` at two
  spaces. Inline hierarchical vocabularies remain compact, with every ancestor
  explicit in the same traversal order.

The [example](#example) is in normal form, except for its comments.

## Identity sidecar

`<Namespace>.ids` is a tab-separated file mapping normal-form paths to stable
source identifiers (for example, record IDs in the system the ontology was
imported from), sorted by path:

```text
Dimensions/RiskTolerance	...
Dimensions/RiskTolerance:Low	...
Finance/Bond	(overlay)
Finance/Household.hasMember.Finance/Person	0190f...
Finance/Instrument	019d2783-...
Finance/Instrument.Bond.CouponRate	019d2783-...
```

| Element | Path |
| --- | --- |
| Type, entity, facet, n-ary relation, view | Its path |
| Binary relation | `S.verb.T` with full paths |
| Entity/relation/structure attribute | `Owner.Attr` |
| Facet attribute | `Subject.Facet.Attr` |
| Relation role | `Relation.Role` |
| Vocabulary value | `Type:Value` |

For a hierarchical value, `Value` is the full path, for example
`Dimensions/Category:Food/Fruit/Apple`. Ancestors may have their own identifiers.

The sidecar is not part of the agent-facing text. Paths without a source
identifier are omitted or marked `(overlay)`/`(authored)` for elements that do not
exist in the source.

## JSON form

The interchange form for tools that should not parse the text. Text and JSON
convert losslessly (comments excepted); the structure is defined by
[`ontology.schema.json`](../../src/json/ontology.schema.json). An excerpt of the
[example](#example):

```json
{
  "format": "onto.ontology/1",
  "namespace": "Finance",
  "header": { "rev": "2026-11-10", "src": "import", "card": "?", "cards": "assumed" },
  "uses": { "D": "Dimensions" },
  "decls": [
    { "kind": "type", "path": "Dimensions/Money/USD", "def": { "builtin": "Amount" }, "ann": { "cur": "USD" } },
    { "kind": "type", "path": "Dimensions/PersonName", "fields": [{ "name": "Surname", "card": "?", "type": { "builtin": "Text" } }] },
    { "kind": "type", "path": "Dimensions/RiskTolerance", "def": { "values": ["Low", "Medium", "High"], "open": false }, "ann": { "ordered": true } },
    { "kind": "entity", "path": "Finance/Person", "base": "Finance/Party", "doc": "A natural person",
      "attrs": [
        { "name": "Age", "card": "?", "derived": true, "type": { "path": "Finance/Years" },
          "deps": [{ "input": "AsOf" }, { "local": "DateOfBirth" }], "ann": { "rule": "?" } },
        { "name": "Email", "card": "?", "type": { "builtin": "Text" }, "ann": { "key": true } }
      ] },
    { "kind": "facet", "path": "Finance/Investing/Investor", "subject": "Finance/Person", "doc": "Contributed by the Investing domain",
      "attrs": [{ "name": "RiskTolerance", "card": "?", "type": { "path": "Dimensions/RiskTolerance" } }] },
    { "kind": "relation", "path": "Finance/Household.hasMember.Finance/Person",
      "participants": [{ "role": "Household", "card": "1", "type": "Finance/Household" }, { "role": "Person", "card": "1", "type": "Finance/Person" }],
      "arrow": { "verb": "hasMember", "inverse": "memberOf", "counts": "1:*" },
      "attrs": [{ "name": "Role", "card": "?", "type": { "values": ["Adult", "Dependant"], "open": false } }] },
    { "kind": "relation", "path": "Finance/Trade",
      "participants": [
        { "role": "Account", "card": "1", "type": "Finance/Account" },
        { "role": "Counterparty", "card": "*", "type": "Finance/Party" },
        { "role": "Instrument", "card": "1", "type": "Finance/Instrument" },
        { "role": "Trader", "card": "+", "type": "Finance/Person" }
      ],
      "attrs": [{ "name": "Side", "card": "?", "type": { "values": ["Buy", "Sell"], "open": false } }],
      "ann": { "kind": "event" } },
    { "kind": "view", "path": "Finance/PortfolioReview", "doc": "What a portfolio review needs",
      "lines": [{ "path": "Finance/Household", "member": "hasMember" }, { "path": "Finance/Person", "facets": ["Investor"] }] }
  ],
  "ids": { "Finance/Instrument": "019d2783-..." }
}
```

- `decls` are in normal-form order. Every path is fully qualified (aliases are
  resolved); `uses` only records the aliases used to print the text form.
- Defaults are **explicit**: every attribute has `card` (the `@ontology card=`
  default applied), every participant has `card` (`1` by default) and every
  binary `arrow` has `counts` (`@ontology rel=` applied). `header` keeps the
  defaults so the text form can omit them again.
- Absent optional members are omitted, never `null`: no `type` means unspecified,
  no `attrs` means none, no `base`/`doc`/`ann`/`inverse`.
- Type expressions: `{"builtin": "Text"}`; `{"path": P}` for a declared type or an
  entity (a reference); `{"path": P, "attr": "A.B"}` reuses an attribute's type;
  `{"values": [...], "open": bool}` for a vocabulary; `{"unknown": true}` for `...`;
  `{"range": <type>}` for `Range<T>`.
- Hierarchical vocabularies use the same flat `values` array with full value
  paths and `"hierarchical": true` in the declaration's `ann` (or the attribute's
  `ann` for an inline vocabulary). Every ancestor is explicit; values follow
  the tree's normal-form traversal order. JSON input may omit ancestors, which
  are inferred as in compact text. No nested JSON tree is needed. For example:

  ```json
  {
    "kind": "type",
    "path": "Finance/Category",
    "def": {
      "values": ["Food", "Food/Fruit", "Food/Fruit/Apple"],
      "open": false
    },
    "ann": { "hierarchical": true }
  }
  ```

- Dependencies: `{"local": "A"}`, `{"input": "AsOf"}` (`$AsOf`),
  `{"path": P, "attr": "A"}`, `{"ellipsis": true}` (`...`), in normal-form order.
- Annotations are an object in normal-form key order; values are tokens (strings)
  and flags are `true`.
- A binary relation's `path` is `S.verb.T` and its roles are derived as in the text
  form; both are written out so consumers need not derive them.
- `{"kind": "domain", "path", "doc"?}`; `{"kind": "map", "path", "from", "to",
  "lines": [{"from", "match", "to", "doc"?}], "ann"?, "doc"?}` (`from`/`to` are
  full type paths; line values are names, or full value paths for hierarchical
  vocabularies). A `- FromValue` line is `{"from", "doc"?}`.
- `ann.context`, `ann.ctx` and `ann.extends` are full paths, and so is the `V`
  of a `?:V` qualifier.
- `ids` optionally carries the identity sidecar (same paths and identifiers).

Reading JSON prints its normal-form text and parses that, so every rule of this
spec applies; JSON that does not survive the round trip (invalid names, tokens,
or a `path`/role inconsistent with the participants) is rejected. The schema is
structural only: references, collisions and cycles are checked by loading.

## Meta domain

Data sometimes refers to the ontology itself: a questionnaire question to the
attribute its answer populates or the relation role it fills, a rule to the
vocabulary it ranges over. The `Meta` domain describes an ontology as instances
of itself, so that such references are relations to instances rather than paths
copied as text.

```text
Meta/Concept {layer=Reference}
  1 Path Meta/Path {id=key}
  1 Kind Meta/Concept/Kind
  ? ParticipationCounts Text
  ? Description Text
Meta/Attribute {layer=Reference}
  1 Path Meta/Path {id=key}
  1 IsRequired Boolean
  1 IsMultiple Boolean
  ? Description Text
Meta/Field {layer=Reference}
  1 Path Meta/Path {id=key}
  1 IsRequired Boolean
  1 IsMultiple Boolean
  ? Description Text
Meta/Role {layer=Reference}
  1 Path Meta/Path {id=key}
  1 IsRequired Boolean
  1 IsMultiple Boolean
Meta/Dimension {layer=Reference}
  1 Path Meta/Path {id=key}
  ? Kind Meta/Dimension/Kind
  * Values Text
  ? IsOpen Boolean
  ? IsOrdered Boolean
  ? Description Text
Meta/Concept -hasAttribute/isAttributeOf-> Meta/Attribute 1:*
Meta/Concept -hasRole/isRoleOf-> Meta/Role 1:*
Meta/Dimension -hasField/isFieldOf-> Meta/Field 1:*
Meta/Field -hasDimension/isDimensionOf-> Meta/Dimension *:?
Meta/Field -refersTo/isReferredToBy-> Meta/Concept *:?
Meta/Attribute -hasDimension/isDimensionOf-> Meta/Dimension *:?
Meta/Attribute -refersTo/isReferredToBy-> Meta/Concept *:?
Meta/Role -refersTo/isReferredToBy-> Meta/Concept *:?
Meta/Dimension -isBasedOn/isBaseOf-> Meta/Dimension *:?
Meta/Dimension -extends/isExtendedBy-> Meta/Dimension *:?
```

Neither the declarations nor the instances are written by hand.
`onto meta --decl` prints the declarations as a file of the ontology (same
namespace and header); `onto meta` prints the instances as
[observations](spec-02-observations.md):

| Instance | One per | Notes |
| --- | --- | --- |
| `Meta/Concept` | Entity, facet, relation (n-ary or binary) | `Kind` is `Entity`, `Facet` or `Relation`. Only binary relations carry `ParticipationCounts`, the effective `L:R` including the header default. |
| `Meta/Field` | Field of a declared structure | Same cardinality flags, description and type links as an attribute. `hasField` links the declaring dimension to the field. |
| `Meta/Attribute` | Attribute, on the concept that declares it | `IsRequired` for `1` and `+`, `IsMultiple` for `*` and `+`; roles are not attributes |
| `Meta/Role` | Participant of a relation, on the relation | A role of an n-ary relation, or an end of a binary relation, named as its [roles](#binary-shorthand) are (`Subject` and `Object` when both ends have the same type). `IsRequired` and `IsMultiple` read the participant cardinality (default `1`) as an attribute's; each end of a binary relation is `1`, as a link has one subject and one object |
| `Meta/Dimension` | Built-in type in use, type declaration, vocabulary written in an attribute | `Kind` is `Builtin`, `Vocabulary`, `Value` (a named scalar), `Structure` or `Range`; an alias takes the kind and values of what it names. `Range<T>` written in an attribute is one dimension per `T`, with path `Range<T>` and handle `<T handle>__Range` |

- `Path` is relative to the ontology namespace: `Person`, `Person.Email`,
  `D/AssetClass`, `Household.hasMember.Person.Role`. A built-in's path is its
  name. A vocabulary written in an attribute has the attribute's path. A role's
  path is its relation's path and its name: `Trade.Trader`,
  `Household.hasMember.Person.Person`.
- The handle of an instance is its path with `/` written `_` and `.` written
  `__` (`D_AssetClass`, `Person__Email`, `Trade__Trader`); a vocabulary written
  in an attribute adds `__Values`. The document declares `@scope
  onto:<Namespace>`, so the handles are stable and other documents of that scope
  can refer to them.
- `hasDimension` links an attribute to the dimension of its type; attribute
  reuse (`Owner.Attr`) takes the reused attribute's dimension. An attribute that
  refers to a concept has none: `refersTo` links it to that concept instead.
- `hasRole` links a relation to its roles, and `refersTo` links a role to the
  concept whose instances take it. A relation's attributes and roles share one
  namespace, so a role and an attribute never have the same path.
- `isBasedOn` links a named type to the type it is defined as
  (`D/Money/USD = Amount`), and a range to the type of its bounds.
- `extends` links a vocabulary [extension](#extensions) to the vocabulary it
  extends, whose `Values` include the extension's.
- `Description` is the element's doc string.
- Inherited attributes are not repeated on specialisations, nor structure
  fields on aliases. A consumer with `ItemField Meta/Path` can migrate to
  `ItemField Meta/Field`, replacing `Address.Street` with a reference to
  `Address__Street:Meta/Field`. The `Meta` domain describes itself too.

When an ontology declares the `Meta` domain (`onto meta --decl`), observations
checked against it may refer to its records, e.g. a question that
`populates Person__Email:Meta/Attribute`. Such references are checked against
what `onto meta` generates for the ontology:

- an instance typed `Meta/Concept`, `Meta/Attribute`, `Meta/Role` or
  `Meta/Dimension` must be a record `onto meta` generates with that type
  (`meta.unresolved`; a role is not a `Meta/Attribute`), so renaming
  `Person.Email` breaks the observations that refer to it;
- a value of type `Meta/Path` must name an element (`meta.path`): a path
  `onto meta` generates, a declaration, or an attribute, facet attribute, role
  or structure field under a declaration (`Address.Street`, a field that has no
  record of its own).

## Changes

`onto diff` (`ontologyDiff` in Python) compares two normal forms (and their sidecars) and writes one
change per line, sorted by path:

```text
~ D/AssetClass +Fund -MutualFund
~ Household.hasMember.Person counts *:* => 1:*
~ Instrument doc
> Instrument.BondCouponRate => Instrument.Bond.CouponRate
> Instrument.ISIN => Instrument.Isin
- Instrument.Ticker
~ Person.Age type Number => Years
~ Person.Email card ? => 1
~ Person.Email ann +key
+ Person.Name D/PersonName
```

| Marker | Meaning |
| --- | --- |
| `+` | Added element (with its normal-form line) |
| `-` | Removed element |
| `>` | Renamed or moved; matched by sidecar identifier |
| `~` | Changed: `type`, `card`, `counts`, `ann`, `base`, `kind`, vocabulary values, participants, `doc` |

Without sidecar identifiers, renames appear as `-` and `+`.

[`onto snap`](spec-07-cli.md#onto-snap-file---format-jsononto) creates a normalized
JSON or text snapshot from an explicit set of ontology files. `onto diff`
compares two such sets or snapshots as combined models: moving declarations
between source files is not a model change. Its JSON output carries structured
before/after values; the text above is a change report, not ontology source.
