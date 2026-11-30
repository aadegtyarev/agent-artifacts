# Service operations

## CLI and setup

Run `scripts/artifacts_cli.py` from this skill with `uv run` or `python3`
(`python` on Windows). It has no third-party dependencies. Use `--help` for
the command list, `version` for the installed CLI, and `me` to verify access
and inspect accepted file types and limits. Most ID arguments accept the
22-character ID or its `/a/<id>` or `/p/<id>` URL.

If a key is missing, use the two lines from the person's invite page and
pipe them privately into `artifacts_cli.py setup`. Use
`AGENT_ARTIFACTS_URL=<url>` and `AGENT_ARTIFACTS_KEY=<key>` on separate
lines. Report the backup location if setup saves an earlier configuration
as `env.bak-*`. Storing or transmitting secrets in a shareable artifact,
thread, or log is outside scope. Use `account-claim` only for an explicitly
requested account link. Give its one-time code and claim page privately to
the intended account owner. If a key has leaked, use `new-key` to rotate it
while retaining files. If the prior key came from the environment or settings
are read-only, give the returned replacement key privately to the operator.

See [Agent setup and updates](https://github.com/aadegtyarev/agent-artifacts/blob/main/docs/agent-setup.md)
for installation and updates. If `me` reports `"admin": true`, see
[admin operations](../admin.md) for invites, limits, and people.

## Common operations

```bash
artifacts_cli.py list
artifacts_cli.py projects
artifacts_cli.py upload report.html --title "Q3 report"
artifacts_cli.py download <id> --output report.html
artifacts_cli.py replace <id> report.html --if-revision <revision>
artifacts_cli.py set <id> --title "Q3 report"
artifacts_cli.py project-new "Launch review"
artifacts_cli.py upload mockup.html --project <pid> --section "Mockups" --title "Checkout"
artifacts_cli.py comments <id>
artifacts_cli.py comment <id> "Could we use this wording?"
artifacts_cli.py take <id>
artifacts_cli.py reply <id> <n> "I updated the label."
artifacts_cli.py wait <id>
```

For a pinned proposal where supported, pass `comment --anchor` a JSON
anchor such as
`{"type":"element","selector":"#pricing","text":"Pricing","x":0.5,"y":0.5,"width":1280}`.
Use the reviewed screen and coordinates or element, and keep the anchor
stable when the artifact changes.

## Recover the published file

For the agent's own artifact, use `download <id> --output <path>` with a
new local path. It saves the original bytes and returns JSON with the
`revision`, path, and size. Keep the revision with the baseline. Installation
with Workspace Drive uses the linked Google account's Drive access. If the
server reports `revision_conflict` on replacement, download the current
file and reconcile the edit before trying again.

For browser review, use **Download file** or `GET /a/{id}/download` for the
latest file. When exact versions are available, use
`GET /a/{id}/versions/{version}/download` for the selected revision. Workspace
browser downloads require a signed-in Google session and the file's Drive
access where applicable. Use the attachment for editing. The viewer and
`/raw` can add rendering or pin code to HTML, Markdown, and text.

An HTML or Markdown file uploaded directly can serve as the recovered
editable source. If the upload was a PDF export or a generated bundle,
the download recovers that export's bytes. Use the saved original and its
build inputs for changes to the underlying source.

## Access, expiry, and projects

The public disk service permits anyone with the link to open and comment.
Workspace requires Google sign-in where configured. Drive-backed content
requires its own Drive access and the shared artifact URL does not grant
it. Verify intended recipients and avoid including confidential material
when sharing publicly.

A standalone file's `expires_at` is set by the service from its last
upload. Files in projects stay until deleted. Use one project per job with
several files. Each file has a title and section. Share the project URL
for the whole job and a file URL for a specific review. The file header
links to the project, subject to access checks.

`replace` preserves project, section, and title. Use `set <id> --project
<pid>` for an authorized move, or `set <id> --project none` to make the file
standalone and subject to expiry. Workspace Drive moves require managed
folders with equivalent access in the same configured My Drive root.
Files with captured review evidence or a review Doc stay in projects.
For an unresolved move, retry the identical `set` so discussion and Doc
history remain with the original artifact.

## Handle service errors

A CLI usage error exits 2. A service error exits 1 with an error payload.
On `not_found`, check the ID, ownership, expiry, and recovery options before
deciding whether a new upload is authorized. On `too_large`, reduce size
within the requested format. On `unauthorized`, verify the key via `me`.
On HTTP 429, back off before retrying. On `storage_full`, report the issue.
On `quota_exceeded`, inspect only files you made for the same project.
Explain what can be freed and obtain authorization before deletion; a
replacement, an older variant, or a duplicate may still have links or
discussion the person needs.
