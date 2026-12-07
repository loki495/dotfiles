# Atlas at merge

Reference for the `git-workflow` skill (rule 733).

A session that changes an atlas subsystem does not refresh or stamp the atlas. At the commit or
merge it writes one `atlas <subsystem>: <change>` line per touched subsystem in its dibs block
(Claude Code), or appends the line under `## Pending since last refresh` on the atlas parent
(other agents). The hint queue and that section are maintained by `ai/scripts/atlas-refresh.py`.

A queued hint whose repository no longer resolves (a deleted worktree, a moved project) is adopted
only when its commit is already in the atlas repository or that parent already shows the hint, and
is skipped with a warning otherwise. One dead path never stops the other hints from syncing.

When a subsystem is absorbed into another, keep its `subsystem:` comment as a tombstone with a
`retired: merged into <id> (comment N)` line and no `verified-at` or `owned_paths`; the helper skips
it as a pointer, while a comment with neither the fields nor the tombstone still marks the atlas
malformed.

A git post-merge hook (`atlas-refresh.py install-hooks` adds it to every atlas repo) queues the
repo; a headless Sonnet `/feature-atlas-subsystem` session per stale subsystem then refreshes it,
immediately when the Claude 5h quota is at most 70%, otherwise in the 03:50 nightly batch.

Reading an atlas whose Verified at is behind the code: `git log --stat <stamp>..HEAD --
<owned_paths>`, trust the code over the comment, read the Pending hints for that subsystem. Never
push, open a PR or merge on account of a stale atlas. The push guard only mentions staleness in its
confirmation prompt; the commit gate reminds you which subsystems a commit touches and refuses a
false `Docs: updated` line.
