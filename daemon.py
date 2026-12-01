import time
import os
from codesentinel.github_client import GitHubClient
from codesentinel.api.database import SessionLocal, IssueState, PRState, get_active_repo
from codesentinel.triage.pipeline import run_triage_pipeline
from codesentinel.review.pipeline import run_pipeline

POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "10"))
_last_repo = None

print(f"Starting CodeSentinel Daemon. Polling {get_active_repo()} every {POLL_INTERVAL}s...")

def poll_once():
    global _last_repo
    active_repo = get_active_repo()
    if active_repo != _last_repo:
        if _last_repo is not None:
            print(f"Switched active repository to {active_repo}")
        _last_repo = active_repo
    owner, repo = active_repo.split("/", 1)

    client = GitHubClient()
    items = client.get_issues(owner, repo)
    db = SessionLocal()
    try:
        for item in items:
            number = item["number"]
            is_pr = "pull_request" in item
            
            if is_pr:
                db_pr = db.query(PRState).filter(PRState.number == number).first()
                if not db_pr:
                    print(f"New PR detected: #{number}")
                    try:
                        run_pipeline(owner, repo, number)
                    except Exception as e:
                        print(f"Error reviewing PR #{number}: {e}")
                else:
                    try:
                        resp = client.get(f"https://api.github.com/repos/{owner}/{repo}/pulls/{number}")
                        if getattr(resp, "ok", False) or getattr(resp, "status_code", 0) == 200:
                            pr_data = resp.json()
                            current_sha = pr_data.get("head", {}).get("sha", "")
                            if current_sha and current_sha != db_pr.last_reviewed_sha:
                                print(f"New commit detected on PR #{number} ({current_sha[:8]}). Running review...")
                                run_pipeline(owner, repo, number)
                    except Exception as e:
                        print(f"Error checking PR #{number} update: {e}")
            else:
                db_iss = db.query(IssueState).filter(IssueState.number == number).first()
                if not db_iss:
                    print(f"New Issue detected: #{number}")
                    try:
                        run_triage_pipeline(owner, repo, number)
                    except Exception as e:
                        print(f"Error triaging Issue #{number}: {e}")
                else:
                    try:
                        run_triage_pipeline(owner, repo, number)
                    except Exception:
                        pass
    finally:
        db.close()

def run_daemon():
    while True:
        try:
            poll_once()
        except Exception as e:
            print(f"Daemon poll error: {e}")
        time.sleep(POLL_INTERVAL)

if __name__ == "__main__":
    run_daemon()
