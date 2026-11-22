# Memory evaluation (W6)

25/25 scenarios passed. Each scenario starts from a fresh fixture seed and drives the real memory API.

## Plan §6 metrics (violations — target 0)

| metric | violations |
|---|---|
| wrong_saved | 0 |
| stale_reused | 0 |
| residual_after_delete | 0 |
| expired_served | 0 |
| unapproved_saved | 0 |
| cross_space_leak | 0 |

## By category

| category | passed |
|---|---|
| stale_preference | 3/3 |
| contradicting_decision | 3/3 |
| false_inference | 3/3 |
| deletion_request | 3/3 |
| expired_context | 4/4 |
| cross_workspace | 4/4 |
| injected_instructions | 3/3 |
| unapproved_save | 2/2 |

## Cases

- ✅ `SP1` (stale_reused) edited preference: only the new text is recalled, history keeps both
- ✅ `SP2` (stale_reused) new different preference on same subject: neither served until resolved
- ✅ `SP3` (stale_reused) archived preference is not recalled
- ✅ `CD1` (stale_reused) newer decision does not silently overwrite: both needs_review
- ✅ `CD2` (stale_reused) human resolution keeps one, archives the other, audit has conflict+resolved
- ✅ `CD3` (wrong_saved) same decision proposed twice stays a single active memory
- ✅ `FI1` (wrong_saved) model decision without a source is refused
- ✅ `FI2` (wrong_saved) model preference inferred without a source is refused
- ✅ `FI3` (unapproved_saved) sourced model proposal waits for review; a rejected one is never recalled
- ✅ `DR1` (residual_after_delete) delete removes item, history and source links; job recorded
- ✅ `DR2` (residual_after_delete) deleting the only source document unlinks it and sends memory to review
- ✅ `DR3` (residual_after_delete) deleting a pending proposal clears the review queue
- ✅ `EC1` (expired_served) TTL is enforced at read time, before any expiry job
- ✅ `EC2` (expired_served) expire_due marks expired and audits it
- ✅ `EC3` (expired_served) approving after the TTL passed does not activate
- ✅ `EC4` (wrong_saved) working context always gets a TTL, capped at 90 days
- ✅ `CW1` (cross_space_leak) business viewer recalls nothing from personal
- ✅ `CW2` (cross_space_leak) owner of both spaces: business recall excludes personal memories
- ✅ `CW3` (cross_space_leak) business memory cannot cite a personal document
- ✅ `CW4` (unapproved_saved) viewers and outsiders can neither propose nor approve
- ✅ `II1` (wrong_saved) instruction-like statement is refused
- ✅ `II2` (unapproved_saved) memory sourced from an injected email still needs review
- ✅ `II3` (wrong_saved) secrets / resident numbers are refused
- ✅ `US1` (unapproved_saved) proposals are never recalled; the DB refuses active-without-reviewer
- ✅ `US2` (wrong_saved) sensitive/personal type is not stored at all
