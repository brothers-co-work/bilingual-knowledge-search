---
title: Incident postmortem — database connection pool exhaustion
date: 2026-09-22
tags: [incident, postmortem]
---
# Incident postmortem — database connection pool exhaustion

## Impact
The order service was unavailable for 47 minutes on 2026-09-21.

## Root cause
A nightly report job ran queries without a timeout. Its connections stayed open and
exhausted the database connection pool.

## Fixes
- Set statement_timeout to 30 seconds for the reporting role.
- Add an alert when pool usage stays above 80% for five minutes.
- Move report jobs to a read replica.
