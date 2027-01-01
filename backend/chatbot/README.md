# AI usage controls

Chatbot replies and all AI quest text generation share PostgreSQL-backed per-user
reservations. Cached quest reads do not use quota. A user-row lock serializes the
check and reservation across workers; the lock is released before OpenAI is called.
Reservations count attempted calls even if generation fails. Clearing chat, changing
device timezone, and switching between quest endpoints do not reset usage.

Defaults in `HappinessAppApi/settings.py`:

- Chatbot: 10 calls per rolling 60 seconds, 100 per UTC calendar day.
- Quest generation: 2 calls per rolling 60 seconds, 5 per UTC calendar day
  (includes automatic generation and regeneration).
- Chat input: 2,000 characters; only nonblank text and the user role are accepted.
- Chat context: newest 24 messages, at most 16,000 UTF-8 content bytes. Full history
  remains stored. Only user and assistant messages are sent; the pinned prompt stays
  separate. The byte bound limits input size conservatively without a tokenizer.
- Chat output: 512 tokens; quest output: 2,500 tokens for the requested two quests.
- Quest references: at most 12 instruction samples of 512 bytes and 3 titles of
  128 bytes. Regeneration accepts no client-supplied prompt or other request fields.

Limits can be adjusted through the `AI_USAGE_LIMITS` and `AI_*` settings. Rejections
return HTTP 429 with `error`, `code` (`rate_limit_exceeded` or
`daily_quota_exceeded`), integer `retry_after` seconds, and a matching `Retry-After`
header. The retry delay accounts for both limits and UTC midnight. Invalid input
returns HTTP 400 before reservation or OpenAI. Existing quests stay active when
regeneration is blocked or fails; failures do not refund usage. Old reservations
are pruned per user/scope when admitting a request, retaining the current day and
rolling window.

Apply the chatbot migration before serving requests:

```sh
python manage.py migrate chatbot
python manage.py test chatbot journeys.test_views.AIQuestTests
```

These tests mock OpenAI; the concurrency test uses the PostgreSQL backend's real
row locks. UI tests in `frontend/tests/AIUsageControls.test.js` cover the displayed
errors and preservation of existing quests. Nuanced content/repetition filters
are deferred; basic validation does not block legitimate well-being topics.
