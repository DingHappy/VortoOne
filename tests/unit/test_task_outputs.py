"""协作任务的完整交付文件（``task_outputs``）：开发 agent 交回分支时，原始说明完整落文件，按页读取。

原先经任务小组测（S6），小组删除后（ADR-034 第 3 批）落文件只走「宿主另给了给对话看的回执」这一条路
（``finish(..., result_summary=...)``）：完整正文写进文件，写不成时不冒充有文件，回执照常交回。
"""
import hashlib

import pytest

from tests.unit.staff_owner_helpers import owner_decide

from src.workflow.tasks.collaboration import CollaborationService
from src.workflow.tasks.errors import CollaborationConflict
from src.workflow.tasks.tasks import TaskLedger
from src.workflow.staff.registry import StaffRegistry
from src.workflow.staff.approvals import StaffApprovals

RECEIPT = '已交回分支（宿主核对的回执）'


def started(tmp_path, owner='owner'):
    work = CollaborationService(str(tmp_path), owner)
    task = work.create('交回报告', 'agent', ['完整正文'], dispatch={'source': 'staff', 'member': 'staff-dev'})
    work.start(task.id, 1)
    return work, task


def complete(tmp_path, text='原交付', **kwargs):
    work, task = started(tmp_path)
    return work, work.finish(task.id, 1, text, result_summary=RECEIPT, **kwargs)


def test_the_complete_utf8_delivery_is_kept_in_a_file(tmp_path):
    text = '公开材料与证据🙂\n' * 1500 + '最后一条事实必须保留'
    _, task = complete(tmp_path, text, tainted=True)
    saved = TaskLedger(str(tmp_path)).load(task.id)
    output = saved.collaboration.get('output')
    assert output is not None, '完整交付必须落文件，不能只剩截断稿'
    path = tmp_path / '.vortoone' / output['path']
    assert path.read_text() == text
    assert output['sha256'] == hashlib.sha256(text.encode()).hexdigest()
    assert output['characters'] == len(text)
    assert output['tainted'] is True


def test_no_receipt_means_no_delivery_file(tmp_path):
    work, task = started(tmp_path)
    done = work.finish(task.id, 1, '普通结果')
    assert done.status == 'done' and 'output' not in done.collaboration


def test_delivery_pages_reconstruct_the_full_unicode_text_after_reload(tmp_path):
    text = '证据🙂\n' * 5000 + '最后一条'
    _, task = complete(tmp_path, text, tainted=True)
    work = CollaborationService(str(tmp_path), 'owner')
    parts, offset = [], 0
    while True:
        page = work.read_output(task.id, 1, offset=offset, limit=7000)
        assert len(page['text']) <= 7000 and page['external_content']
        parts.append(page['text'])
        if page['next_offset'] is None:
            assert page['complete']
            break
        assert not page['complete'] and page['next_offset'] > offset
        offset = page['next_offset']
    assert ''.join(parts) == text
    path = tmp_path / '.vortoone' / task.collaboration['output']['path']
    assert path.stat().st_mode & 0o777 == 0o600


def test_rework_keeps_each_original_delivery_without_reusing_a_failed_round(tmp_path):
    work, task = complete(tmp_path, '第一轮尾部' * 2000)
    work.followup(task.id, 1, '补充证据')
    work.start(task.id, 2)
    work.finish(task.id, 2, '第二轮正文', result_summary=RECEIPT)
    work.followup(task.id, 2, '核对来源')
    work.start(task.id, 3)
    work.finish(task.id, 3, '', error='来源暂不可读取')
    assert work.read_output(task.id, 1, offset=8000)['text'].endswith('第一轮尾部')
    assert work.read_output(task.id, 2)['text'] == '第二轮正文'
    with pytest.raises(CollaborationConflict, match='没有完整交付'):
        work.read_output(task.id, 3)


@pytest.mark.parametrize('mutation', ['path', 'sha256', 'text', 'missing', 'symlink'])
def test_changed_or_missing_output_never_reads_unverified_or_outside_content(tmp_path, mutation):
    work, task = complete(tmp_path)
    reference = task.collaboration['output']
    path = tmp_path / '.vortoone' / reference['path']
    if mutation == 'path':
        reference['path'] = '../outside.txt'
    elif mutation == 'sha256':
        reference['sha256'] = 'f' * 64
    elif mutation == 'text':
        path.write_text('被更换的正文')
    else:
        path.unlink()
        if mutation == 'symlink':
            outside = tmp_path / 'outside.txt'
            outside.write_text('不应读取')
            path.symlink_to(outside)
    assert TaskLedger(str(tmp_path)).save(task)
    with pytest.raises(CollaborationConflict):
        work.read_output(task.id, 1)


@pytest.mark.parametrize('offset,limit', [(-1, 100), (True, 100), (0, 0), (0, 8001), (0, True), (99999, 100)])
def test_delivery_read_rejects_invalid_ranges(tmp_path, offset, limit):
    work, task = complete(tmp_path)
    with pytest.raises(CollaborationConflict):
        work.read_output(task.id, 1, offset=offset, limit=limit)


def test_another_owner_cannot_read_a_delivery_even_with_its_task_id(tmp_path):
    _, task = complete(tmp_path)
    with pytest.raises(CollaborationConflict, match='不属于'):
        CollaborationService(str(tmp_path), 'other').read_output(task.id, 1)


def test_a_failed_file_write_keeps_the_receipt_and_claims_no_file(tmp_path, monkeypatch):
    work, task = started(tmp_path)
    import src.workflow.tasks.task_outputs as outputs
    monkeypatch.setattr(outputs.tempfile, 'NamedTemporaryFile',
                        lambda **kwargs: (_ for _ in ()).throw(OSError('fixture storage error')))
    done = work.finish(task.id, 1, '完整正文', result_summary=RECEIPT)
    assert done.status == 'done' and 'output' not in done.collaboration
    with pytest.raises(CollaborationConflict):
        work.read_output(task.id, 1)


def test_an_oversized_delivery_is_not_saved_as_a_truncated_file(tmp_path):
    from src.workflow.tasks.task_outputs import MAX_OUTPUT_BYTES
    work, task = started(tmp_path)
    done = work.finish(task.id, 1, 'x' * (MAX_OUTPUT_BYTES + 1), result_summary=RECEIPT)
    assert 'output' not in done.collaboration
    assert not list((tmp_path / '.vortoone' / 'tasks' / 'outputs').glob('**/*.txt'))


def test_a_failed_task_receipt_does_not_claim_a_delivery_and_retry_reuses_one_file(tmp_path, monkeypatch):
    work, task = started(tmp_path)
    save = TaskLedger.save
    with monkeypatch.context() as patch:
        patch.setattr(TaskLedger, 'save', lambda ledger, t: False if t.id == task.id and t.status == 'done' else save(ledger, t))
        with pytest.raises(OSError):
            work.finish(task.id, 1, '完整交付', result_summary=RECEIPT)
    assert work.get(task.id).status == 'running' and 'output' not in work.get(task.id).collaboration
    work.finish(task.id, 1, '完整交付', result_summary=RECEIPT)
    assert len(list((tmp_path / '.vortoone' / 'tasks' / 'outputs' / task.id).glob('*.txt'))) == 1


def test_an_output_directory_link_is_never_written_through(tmp_path):
    work, task = started(tmp_path)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (tmp_path / '.vortoone' / 'tasks' / 'outputs').symlink_to(outside, target_is_directory=True)
    done = work.finish(task.id, 1, '正文', result_summary=RECEIPT)
    assert not list(outside.iterdir()) and 'output' not in done.collaboration


def test_old_builtin_delivery_permissions_require_an_explicit_versioned_approval(tmp_path):
    from src.workflow.staff.roles import builtin_roles
    registry = StaffRegistry(str(tmp_path))
    registry._write('roles.json', {'version': 1, 'roles': builtin_roles(legacy=True)})
    old = registry.role('reviewer')
    assert 'read_delivery' not in old['grants']['tools']
    approvals = StaffApprovals(str(tmp_path))
    proposal = approvals.propose('owner', 'role', {'id': 'reviewer', 'revision': old['revision'], 'upgrade': True}, '允许读取本任务交付物')
    assert registry.role('reviewer') == old
    owner_decide(approvals, proposal['id'], True, proposal['digest'])
    updated = registry.role('reviewer')
    assert updated['revision'] == old['revision'] + 1 and 'read_delivery' in updated['grants']['tools']
