# wordpress-archive Specification

## Purpose

Keeps a restricted, independently readable record of the migration for
operators, including content with no CMS equivalent. Websites can resolve
legacy IDs independently of this private record and the migration tool.

## Requirements

### Requirement: Every WordPress object has a raw record
Loading a snapshot SHALL account for each WordPress object of the
kinds post, category, tag, group, topic, user and media. The operator export
SHALL retain the original JSON including source and rendered post bodies, original
slug and term IDs. The only exceptions are credentials and post passwords:
the fact that a post is protected SHALL be retained instead of its password.

#### Scenario: Retired post
- **WHEN** a snapshot containing a retired post is loaded
- **THEN** a raw record for that post exists with its source content, and no
  blog post is created for it

#### Scenario: Field without a CMS equivalent
- **WHEN** a post with event dates is loaded
- **THEN** the event dates are present in that post's raw record

#### Scenario: Content withheld from the editor
- **WHEN** a protected post contains markup that is unsafe to preview
- **THEN** its source and protection flag remain available for restricted
  inspection as escaped text; neither the markup nor the password is exposed
  through the article preview

### Requirement: One record per kind and ID
There SHALL be at most one raw record for each pair of kind and WordPress
ID. Only a newer source version SHALL replace the archived payload. For
objects without a source modification date, compare content from successive
completed snapshots in fetch order. Identical data SHALL NOT be rewritten;
conflicting data of the same age SHALL be reported, not silently replaced.

#### Scenario: Post changed in WordPress
- **GIVEN** a raw record for post 132735 modified on 19 November
- **WHEN** a snapshot with post 132735 modified on 24 November is loaded
- **THEN** there is still one record for post 132735, holding the
  24 November version

#### Scenario: Tag has no modification date
- **GIVEN** two completed snapshots in which tag 1304 has different names
- **WHEN** the newer one is loaded and the older one is replayed
- **THEN** the record keeps the newer name

### Requirement: Source seen and source applied are tracked separately
The migration records and operator export SHALL distinguish the newest source accepted from the version
successfully applied to a CMS object and record an outstanding conflict,
failure or missing dependency. Archiving newer data SHALL NOT by itself
mark the CMS copy up to date.

#### Scenario: Editor conflict on a newer source
- **WHEN** a newer source is archived but an editor's revision prevents loading
- **THEN** the archive keeps the newer payload and identifies the last applied
  version and the unresolved conflict on the same record

### Requirement: Records point to what they became
A raw record SHALL point to the CMS object created from it, if any: a blog
post, category, group, tag, author, image or document. A record with no CMS
object SHALL state why. The original number SHALL remain usable with its
kind even if the CMS assigns a different number. An imported object SHALL
NOT displace an existing CMS object just because their numbers match.

#### Scenario: Look up a hardcoded tag
- **GIVEN** WordPress tag 1304 (`maas`) was imported as CMS tag 27
- **WHEN** a developer looks up the tag record with WordPress ID 1304
- **THEN** it points to CMS tag 27 with slug `maas`, regardless of what
  occupies CMS ID 1304

#### Scenario: Old category is not a destination
- **WHEN** the WordPress Webinars category is loaded
- **THEN** its record keeps the original term and explains that it is not
  a placement category; it does not point to a new CMS category

#### Scenario: Trashed post
- **WHEN** a developer looks up a post first imported as trash
- **THEN** it points to no CMS object and gives the reason "status trash
  is not imported"

#### Scenario: Pending post
- **WHEN** a developer looks up a post first imported as pending
- **THEN** it points to no CMS object and gives the reason "status
  pending is not imported"

### Requirement: Records survive CMS deletions
Deleting a CMS object SHALL NOT delete the accepted source. During a run,
a missing target SHALL be reported. A retained export SHALL identify its
verification time: it records the target as verified then, without implying
that the target still exists today.

#### Scenario: Editor deletes an imported post
- **WHEN** an editor deletes an imported blog post
- **THEN** its source survives and the next verification identifies the
  missing page without changing previously finalised exports

#### Scenario: Replaying an editor's deletion
- **WHEN** a load encounters a previously imported page deleted in the CMS
- **THEN** it reports the missing target for review without automatically
  recreating the page or attaching a different page by slug

### Requirement: Operators can inspect the retained export outside Wagtail
The final handoff SHALL include a restricted, checksummed export indexed by
source kind and ID, complete with outcomes and the final verification report.
Authorised operators SHALL be able to locate a record and read its JSON as
data using standard tools, without WordPress, Wagtail or the importer. No
CMS admin view or public endpoint SHALL expose the archive.

#### Scenario: Investigating a retired post after handoff
- **WHEN** an operator looks up a retired post after the migration job and
  its working database tables are unavailable
- **THEN** its kind, ID, retained source and reason for exclusion can be
  read from the verified export; source HTML is inspected as text

#### Scenario: Editor opens the CMS
- **WHEN** an editor opens Wagtail with or without the migration tool on disk
- **THEN** there is no WordPress archive screen and no route to private payloads

### Requirement: Website-facing IDs survive handoff
A separate verified mapping SHALL identify active legacy references by kind,
exact WordPress number, expected slug and CMS target for the target environment.
It SHALL contain no private source payloads or credentials. A consumer or
compatibility-layer owner SHALL be able to use it without the importer, its
working tables or the private operator export. CMS primary keys need not match
WordPress IDs.

#### Scenario: MAAS filter with different internal numbers
- **GIVEN** the website requests tag 1304 and Wagtail has MAAS as tag 27
- **WHEN** the website uses the handed-off mapping
- **THEN** the filter returns the MAAS articles in either installation state
  of the migration tool, without treating CMS tag 1304 as MAAS
