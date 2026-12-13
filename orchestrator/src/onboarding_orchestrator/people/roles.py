"""Which roles are filled per joiner and which by fixed staff.

Per-joiner roles are columns on the joiner (manager_id ...). Fixed roles are in
people.roles, e.g. a person with roles ["pratishtha"] gets Pratishtha's messages.
"""

from __future__ import annotations

from ..catalog.schema import PERSON_ROLES

JOINER_PEOPLE = {
    "manager": "manager_id",
    "mentor": "mentor_id",
    "domain_owner": "domain_owner_id",
    "recruiter": "recruiter_id",
    "hr_buddy": "hr_buddy_id",
    "work_buddy": "work_buddy_id",
}
# Never stored on a person: the joiner, the joiners of the month (a batch), the agent.
NOT_A_STAFF_ROLE = frozenset({"new_joiner", "month_joiners", "hr_ai_agent"})
STAFF_ROLES = PERSON_ROLES - NOT_A_STAFF_ROLE - set(JOINER_PEOPLE)
# HR: may change joiners and people in the dashboard, and answer or close any task.
HR_ROLES = frozenset({"pratishtha", "shweta", "hr_team"})
