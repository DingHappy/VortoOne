"""测试"""

import pytest
from src.hooks import Hook, HookEvent, HookEventType, HookResult, HookRegistry
from src.skills import SkillMetadata, SkillParser
from src.agents.task_analyzer import TaskAnalyzer, TaskComplexity


# Hook 系统测试
class TestHookSystem:
    def test_hook_event_creation(self):
        """测试 Hook 事件创建"""
        event = HookEvent(
            event_type=HookEventType.TASK_START,
            source="test",
            data={"task": "test task"}
        )
        assert event.event_type == HookEventType.TASK_START
        assert event.source == "test"
        assert event.data["task"] == "test task"
    
    def test_hook_registry(self):
        """测试 Hook 注册表"""
        registry = HookRegistry()
        
        class TestHook(Hook):
            async def execute(self, event: HookEvent) -> HookResult:
                return HookResult(success=True)
        
        hook = TestHook(
            name="test-hook",
            event_types=[HookEventType.TASK_START]
        )
        
        registry.register(hook)
        assert registry.get("test-hook") is not None
        
        hooks = registry.get_hooks_for_event(HookEventType.TASK_START)
        assert len(hooks) == 1
        
        registry.unregister("test-hook")
        assert registry.get("test-hook") is None


# 技能系统测试
class TestSkillSystem:
    def test_skill_metadata(self):
        """测试技能元数据"""
        metadata = SkillMetadata(
            name="test-skill",
            description="Test skill",
            version="1.0.0"
        )
        assert metadata.name == "test-skill"
        assert metadata.version == "1.0.0"
    
    def test_skill_parser(self):
        """测试技能解析器"""
        content = """---
name: test-skill
description: Test skill
version: "1.0.0"
capabilities:
  - testing
---

## Instructions

Test instructions with $arg1
"""
        metadata, instructions, arguments, hooks = SkillParser.parse_content(content, "test")
        
        assert metadata.name == "test-skill"
        assert metadata.description == "Test skill"
        assert "testing" in metadata.capabilities
        assert "$arg1" in instructions


# 任务分析器测试
class TestTaskAnalyzer:
    @pytest.mark.asyncio
    async def test_task_analysis(self):
        """测试任务分析"""
        analyzer = TaskAnalyzer(use_llm=False)  # 固定规则路径，断言确定性结果
        
        analysis = await analyzer.analyze("Implement a REST API endpoint")
        assert analysis.complexity in [
            TaskComplexity.TRIVIAL,
            TaskComplexity.SIMPLE,
            TaskComplexity.MEDIUM,
            TaskComplexity.COMPLEX,
            TaskComplexity.EPIC
        ]
        assert "code_generation" in analysis.required_capabilities
    
    @pytest.mark.asyncio
    async def test_simple_task(self):
        """测试简单任务"""
        analyzer = TaskAnalyzer(use_llm=False)  # 固定规则路径，断言确定性结果
        
        analysis = await analyzer.analyze("fix typo in readme")
        assert analysis.complexity == TaskComplexity.TRIVIAL


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
