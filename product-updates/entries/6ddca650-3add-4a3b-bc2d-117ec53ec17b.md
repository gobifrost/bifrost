---json
{
  "id": "6ddca650-3add-4a3b-bc2d-117ec53ec17b",
  "revision": 1,
  "published_at": "2026-12-15T23:33:14Z",
  "title": "Count matching records by group",
  "visibility": "highlight",
  "area": "Developer Tools",
  "type": "New",
  "action_required": false,
  "security_review": {
    "status": "not_required"
  },
  "sources": [
    {
      "pr": 1722,
      "role": "implementation"
    }
  ],
  "contributors": [
    {
      "login": "jackmusick",
      "profile_url": "https://github.com/jackmusick",
      "source_pr": 1722
    }
  ],
  "eligibility": {
    "requires_prs": [
      1722
    ],
    "requires_commits": []
  },
  "assets": [],
  "review": {
    "status": "approved",
    "evidence": [
      "https://github.com/gobifrost/bifrost/pull/1722",
      "Jack approved the exact title and body in T3 Code on 2026-12-15. Copy reviewed for clarity, SDK naming and the caller's read permissions."
    ]
  },
  "in_app": true
}
---

Apps and workflows can now use `tables.count()` to filter records and get counts by field in one request. Counts include only records the caller can read.
