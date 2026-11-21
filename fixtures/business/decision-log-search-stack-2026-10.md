---
title: Decision log — search stack (October 2026)
date: 2026-10-02
tags: [decision, search]
---
# Decision log — search stack (October 2026)

## Decision
Start the knowledge engine with a PostgreSQL full-text search baseline only.
Vector search is deferred until the lexical baseline has been measured on a fixed question set.

## Reasoning
One database keeps ACL, documents and search together. Measuring a baseline first
prevents buying a complex search product without evidence.

Owner: platform team. Status: accepted.
