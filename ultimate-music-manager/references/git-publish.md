# Pulling and publishing repo changes to GitHub

Scope: the `ultimate-music-manager` repo (`https://github.com/fkurevija/ultimate-music-manager`), branch `main`; clone at `/home/fkurevija/ultimate-music-manager`.

## Updating the clone from remote

**Standing rule: pull `main` before using UMM.** The user updates the GitHub remote independently; when a session needs the repo, bring the clone up to date first.

1. **Fetch and measure.** `git fetch origin && git rev-list --left-right --count main...origin/main` — `0 <N>` (local-ahead, remote-ahead) means a clean fast-forward via `git merge --ff-only origin/main`. With 0 local-ahead there is nothing to rebase or merge; do not create merge commits.
2. **Local tracked changes block the pull** when incoming commits touch the same files. `git stash push -m "<reason>" <paths>`, then merge. Never `checkout --` or `reset --hard` to unblock a pull.
3. **The stash is a safety net, not a to-do.** After the merge, pop only if the stashed draft is still needed. If the update supersedes it, leave the stash: popping conflicts with the rewritten file and can resurrect replaced work — local drafts often carry hardcoded secrets that the committed version deliberately removed.
4. **Untracked local files block the pull when the remote adds the same path.** Move the local copy aside, pull, then diff the two and keep the intended one.
5. **Prove supersession before deleting leftovers.** Before removing untracked drafts or `*.bak` files that an update appears to have replaced: diff each local file against `git show origin/main:<path>` with renames/spelling normalized (a local file may duplicate an incoming file under a different name — an intentional rename, not divergent work); set-diff function/class symbols; grep the tree and tests for calls to any symbol only the local file has; compile-check the incoming files (`python -m py_compile`). Report what would be lost and let the user decide — untracked files are unrecoverable once deleted.

## Publishing

1. **Check first.** Run `git status --short`. Stage files by name. `.env` must never appear in the commit (see the credential rules in SKILL.md).
2. **Identity.** Set repo-local `user.name` and `user.email` if the host has no global identity. On this host the first commit failed without them.
3. **Pull before push.** A push is rejected with "fetch first" when the remote has commits you lack. Use `git pull --no-rebase origin main`. A plain `git pull` refuses divergent branches until a strategy is given.
4. **Force-push to `main` is refused** by branch protection. If `.env` or a secret is accidentally committed:
   - Rotate the credential at the provider's dashboard immediately.
   - Purge locally: `git filter-branch --index-filter 'git rm --cached --ignore-unmatch .env' --prune-empty --tag-name-filter cat -- --all`, then `git reflog expire --expire=now --all && git gc --prune=now`.
   - Push clean history to a temp branch (e.g. `clean-main-no-env`) and reset `main` via GitHub Settings → Branches — force-push to `main` is declined.
   - Add `.env` to `.gitignore` and verify with `git check-ignore -v .env`.
   Committed secrets stay in public history on protected branches; rotation is the only reliable remediation.
5. **Pushes to `main` can report "Bypassed rule violations"** and still succeed. Report that in the summary to the user.
6. **Remote URL.** Keep the plain `https://github.com/<owner>/<repo>.git` form. Never put a token in it (see the credential rules in SKILL.md).
