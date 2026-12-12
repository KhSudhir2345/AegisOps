"""Policy matching: incident -> allowlisted rule (or escalate)."""

ALLOWED_ACTIONS = {"rollback_deployment", "delete_pod", "rollout_restart", "scale_up"}


class Policy:

    def __init__(self, rules, options):
        self.rules = rules
        self.options = options
        for rule in rules:
            for action in rule.get("actions", []):
                if action not in ALLOWED_ACTIONS:
                    raise ValueError(f"policy rule {rule.get('name')} uses non-allowlisted action {action}")

    def match(self, incident):
        """
        Return (rule, reason). rule is None when the incident must be escalated.
        Rules are evaluated top to bottom; the first match wins.
        """
        source = incident.get("probable_source")
        if not source or incident.get("uncertain"):
            return None, "root cause uncertain (no defensible probable source)"

        if source not in self.options.get("allowed_deployments", []):
            return None, f"{source} is not an allowlisted deployment"

        category = incident.get("category")
        confidence = float(incident.get("confidence") or 0.0)
        closest = None
        for rule in self.rules:
            if "default" in rule:
                break
            match = rule.get("match", {})
            if match.get("category") and match["category"] != category:
                continue
            if match.get("source") and match["source"] != source:
                continue
            if confidence < match.get("min_confidence", 0.0):
                closest = closest or rule
                continue
            return rule, f"matched rule {rule['name']}"

        if closest:
            return None, (f"confidence {confidence:.2f} below the minimum "
                          f"{closest['match'].get('min_confidence')} of rule {closest['name']}")
        return None, f"no remediation rule for category '{category}'"
