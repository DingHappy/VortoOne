"""哪些协作任务归常驻 agent 服务管（原 team_roster；任务小组已按 ADR-034 第 3 批删除）。"""


def is_managed(task):
    return task.collaboration.get('dispatch', {}).get('source') == 'staff'
