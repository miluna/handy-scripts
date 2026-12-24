import logging
from pathlib import Path
import re
import subprocess

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
logger = logging.getLogger()

PROTECTED_BRANCHES = {"main", "master"}


def run_git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def parse_branch_line(line: str) -> tuple[str | None, str]:
    """Return (marker, branch_name) for a line of `git branch` output."""
    stripped = line.strip()
    if not stripped:
        return None, ""
    parts = stripped.split()
    if parts[0] in ("*", "+"):
        if len(parts) < 2:
            return parts[0], ""
        return parts[0], parts[1]
    return None, parts[0]


def get_deleted_branches(branch_stdout: str) -> list[str]:
    deleted_branch_names = []
    eng_deleted_branch_pattern = re.compile(".*: gone].*")
    esp_deleted_branch_pattern = re.compile(".*: desaparecido].*")
    for line in branch_stdout.splitlines():
        logger.debug(f"Processing {line}")
        if eng_deleted_branch_pattern.match(line) or esp_deleted_branch_pattern.match(
            line
        ):
            marker, branch_name = parse_branch_line(line)
            if marker == "*" or not branch_name or branch_name in PROTECTED_BRANCHES:
                continue
            deleted_branch_names.append(branch_name)
            logger.debug(f"Branch will be deleted: {branch_name}")

    logger.info(f"Detected gone branches to delete: \n {deleted_branch_names}")
    return deleted_branch_names


def get_merged_branches(target_ref: str) -> list[str]:
    merged_result = run_git("branch", "--merged", target_ref)
    if merged_result.returncode != 0:
        logger.warning(
            f"Could not list branches merged into {target_ref}: {merged_result.stderr.strip()}"
        )
        return []

    merged_branch_names = []
    for line in merged_result.stdout.splitlines():
        marker, branch_name = parse_branch_line(line)
        if marker == "*" or not branch_name or branch_name in PROTECTED_BRANCHES:
            continue
        merged_branch_names.append(branch_name)

    logger.info(
        f"Detected branches merged into {target_ref}: \n {merged_branch_names}"
    )
    return merged_branch_names


def get_main_ref() -> str | None:
    for ref, name in (
        ("refs/heads/main", "main"),
        ("refs/remotes/origin/main", "origin/main"),
    ):
        if run_git("show-ref", "--verify", "--quiet", ref).returncode == 0:
            return name
    return None


def get_worktrees() -> tuple[dict[str, Path], Path | None]:
    """Return (branch_to_worktree_path, main_worktree_path)."""
    wt_result = run_git("worktree", "list", "--porcelain")
    if wt_result.returncode != 0:
        logger.warning(f"Could not list worktrees: {wt_result.stderr.strip()}")
        return {}, None

    branch_worktrees: dict[str, Path] = {}
    main_worktree: Path | None = None
    current_path: Path | None = None
    current_branch: str | None = None

    def flush():
        nonlocal main_worktree
        if current_path is not None:
            resolved = current_path.resolve()
            if main_worktree is None:
                main_worktree = resolved
            if current_branch is not None:
                branch_worktrees[current_branch] = resolved

    for line in wt_result.stdout.splitlines():
        if not line.strip():
            flush()
            current_path = None
            current_branch = None
        elif line.startswith("worktree "):
            current_path = Path(line.removeprefix("worktree ").strip())
        elif line.startswith("branch refs/heads/"):
            current_branch = line.removeprefix("branch refs/heads/").strip()

    flush()
    return branch_worktrees, main_worktree


def get_current_worktree_path() -> Path | None:
    toplevel = run_git("rev-parse", "--show-toplevel")
    if toplevel.returncode != 0:
        return None
    return Path(toplevel.stdout.strip()).resolve()


def delete_old_branches(
    gone_branches: list[str],
    merged_branches: list[str],
    branch_worktrees: dict[str, Path],
    main_worktree: Path | None,
    current_worktree: Path | None,
):
    gone_set = set(gone_branches)
    targets = dict.fromkeys([*gone_branches, *merged_branches])

    for branch in targets:
        wt_path = branch_worktrees.get(branch)
        if wt_path is not None:
            if wt_path == main_worktree or wt_path == current_worktree:
                logger.info(
                    f"Skipping branch '{branch}' (checked out in protected worktree: {wt_path})"
                )
                continue

            logger.info(f"Removing worktree for '{branch}': {wt_path}")
            rm_wt = run_git("worktree", "remove", str(wt_path))
            if rm_wt.returncode != 0:
                logger.warning(
                    f"Could not remove worktree '{wt_path}' for branch '{branch}': "
                    f"{rm_wt.stderr.strip()}"
                )
                continue

        delete_flag = "-D" if branch in gone_set else "-d"
        delete_run = run_git("branch", delete_flag, branch)
        if delete_run.returncode == 0:
            logger.info(delete_run.stdout.strip())
        else:
            logger.warning(
                f"Could not delete branch '{branch}': {delete_run.stderr.strip()}"
            )


def main():
    logger.info("Fetching deleted branches...")
    run_git("fetch", "--prune")

    deleted_remote_branches = run_git("remote", "prune", "origin")
    logger.info(f"Deleted Remote Branches: \n {deleted_remote_branches.stdout}")

    pruned_worktrees = run_git("worktree", "prune")
    if pruned_worktrees.stdout.strip():
        logger.info(f"Pruned worktrees: \n {pruned_worktrees.stdout}")

    branch_list = run_git("branch", "-vv")
    logger.info(f"Branches: \n {branch_list.stdout}")
    gone_branches = get_deleted_branches(branch_list.stdout)

    main_ref = get_main_ref()
    merged_branches = get_merged_branches(main_ref) if main_ref else []
    if not main_ref:
        logger.warning("Could not find 'main' or 'origin/main'; skipping merged check.")

    branch_worktrees, main_worktree = get_worktrees()
    current_worktree = get_current_worktree_path()

    delete_old_branches(
        gone_branches,
        merged_branches,
        branch_worktrees,
        main_worktree,
        current_worktree,
    )


if __name__ == "__main__":
    main()
