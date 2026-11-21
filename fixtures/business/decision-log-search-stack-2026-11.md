---
title: Decision log — search stack update (November 2026)
date: 2026-11-10
tags: [decision, search]
---
# Decision log — search stack update (November 2026)

## Decision
Add pgvector hybrid retrieval in week 4, combining lexical and vector rankings with
reciprocal rank fusion (RRF, k = 60). This supersedes the October 2026 decision to defer vectors.

## Embedding model
A local multilingual embedding model (bge-m3 is the first candidate) so that no document
text is sent to an external embedding API.

Owner: platform team. Status: accepted.
