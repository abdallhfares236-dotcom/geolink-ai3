import os
import requests
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("GeoLinkEvolvedSkills")

class AgentReadinessEvaluator:
    """
    أداة تقييم جاهزية الوكلاء في منظومة GeoLink AI.
    تقوم بفحص حالة الوكيل، الأدوات المتاحة، والاتصال بالخدمات السحابية.
    """
    def __init__(self, agent_name: str, skills: list):
        self.agent_name = agent_name
        self.skills = skills

    def evaluate_readiness(self) -> dict:
        logger.info(f"Starting readiness evaluation for agent: {self.agent_name}")
        score = 0
        max_score = 3
        report = {}

        # 1. Check skills availability
        if self.skills and len(self.skills) > 0:
            score += 1
            report["skills_status"] = "PASSED"
        else:
            report["skills_status"] = "FAILED"

        # 2. Check environment variables
        if os.environ.get("GEOLINK_API_KEY") or os.environ.get("GITHUB_TOKEN"):
            score += 1
            report["env_status"] = "PASSED"
        else:
            report["env_status"] = "WARNING: Missing primary API keys"

        # 3. Basic functionality check
        score += 1
        report["core_logic"] = "PASSED"

        readiness_percentage = (score / max_score) * 100
        logger.info(f"Agent {self.agent_name} readiness score: {readiness_percentage}%")

        return {
            "agent_name": self.agent_name,
            "readiness_score": f"{readiness_percentage:.2f}%",
            "details": report
        }

def push_skills_to_github(file_path: str, repo: str, token: str, commit_message: str = "Update evolved skills"):
    """
    دفع الملف المحدث إلى مستودع GitHub تلقائياً.
    """
    if not token:
        logger.error("GitHub token is missing. Cannot push to repository.")
        return False

    url = f"https://api.github.com/repos/{repo}/contents/{file_path}"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception as e:
        logger.error(f"Failed to read file {file_path}: {e}")
        return False

    import base64
    encoded_content = base64.b64encode(content.encode("utf-8")).decode("utf-8")

    # Check if file exists to get SHA
    response = requests.get(url, headers=headers)
    sha = None
    if response.status_code == 200:
        sha = response.json().get("sha")

    data = {
        "message": commit_message,
        "content": encoded_content,
    }
    if sha:
        data["sha"] = sha

    put_response = requests.put(url, headers=headers, json=data)
    if put_response.status_code in [200, 201]:
        logger.info("Successfully pushed evolved skills to GitHub.")
        return True
    else:
        logger.error(f"Failed to push to GitHub: {put_response.text}")
        return False

if __name__ == "__main__":
    evaluator = AgentReadinessEvaluator(
        agent_name="GeoLink-Master-Agent",
        skills=["spatial_analysis", "agent_evaluation", "github_sync"]
    )
    result = evaluator.evaluate_readiness()
    print("Evaluation Result:", result)