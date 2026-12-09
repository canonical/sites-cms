# 5. Websites read CMS content through Wagtail's v3 API

Date: 2026-12-08 · Status: accepted

## Decision

Websites read content from the CMS through Wagtail's v3 API, mounted at
`/api/v3/`. Where the native endpoints cannot serve a kind of content, an
app adds its own router to the same API, as the blog does at
`/api/v3/blog/`. We do not run a second API beside it.

Mounting v3 also exposes Wagtail's own endpoints: pages, images,
documents, snippets and sites. Anonymous callers can list images and
documents. Writes need an API token.

The CMS is reachable only inside the VPN, and websites call it from their
servers, never from browsers. Only administrators (superusers) create API
tokens, in **Settings → API tokens** or with `manage.py api_tokens`. No
group is given the API token permissions.

## Why

v3 replaces v2, which Wagtail plans to remove in 9.0. Building on it means
its access rules, pagination, error documents and OpenAPI document are
shared by every content type, and improve as Wagtail improves them.

We did not build our own API instance. It would expose less, but it would
be a second API to maintain, and native v3 endpoints should do most of the
work once websites read pages.

## Consequences

- v3 is a preview in Wagtail 8.1. Wagtail's minor version is pinned, and
  the changelog is read on every upgrade. Each content router keeps a
  contract test of its operations in the OpenAPI document.
- A token can write content, so a leaked one is a content incident.
  Websites only read, and need no token.
- Exposing the CMS outside the VPN needs a new decision.
