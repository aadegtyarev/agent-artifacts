# Changelog

## Unreleased

- `artifacts_cli.py wait --take` takes the waiting threads it reports, so
  the person sees the work started as soon as the agent is told. `comments`
  names the threads waiting for the agent, `upload` and `replace` say when
  nothing on the computer watches the file or its project, and a `wait`
  that times out says to start it again.

## 0.2.0 - 2026-12-01

- Added semantic service versions. The installed version appears in Settings.
- Browse Google Drive revisions in the viewer, with their dates, loading
  feedback and comments from the selected revision. Open the stored file in
  Google Drive from the viewer menu.
- Keep saved drafts when showing an updated file. Comment editors on mobile
  expand above the keyboard and scroll with the caret.
- Workspace sessions last up to 72 hours. If a session ends, the viewer
  offers a sign-in link.
