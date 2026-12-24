# Skill effectiveness human review

Skill effectiveness evaluations are advisory records. This review workflow binds
an approval request to the persisted evaluation ID and SHA-256 digest, preventing
a decision from silently referring to a different evaluation payload.

- Only a persisted result with `automatic_promotion=false` and
  `human_review_required=true` may enter the inbox.
- Duplicate pending requests for the same immutable evaluation are reused.
- The inbox filters only `skill.effectiveness.review` records and omits internal
  argument/definition digests.
- Decisions are made through the authenticated approval service.
- Approval or rejection records a human disposition only. It does not activate a
  skill, alter worker permissions, dispatch work, or approve a provider.
- Skill activation remains a separate portable-skill lifecycle with its own
  digest-bound approval.

- The review inbox resolves each approval's argument digest against recent persisted
  evaluations and displays the matched evaluation ID, benchmark, revisions, paired
  case count, win rate, score delta, and verification status. Orphaned or mismatched
  approval records are omitted rather than shown as actionable reviews.
- The GitHub Actions admin workflow is manual-dispatch only, restricted to main,
  and reuses the trusted first-attempt allowlisted GitHub actor identity.
