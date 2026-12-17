"""可选集成。仅在明确选择 DeepEval 的实验中导入第三方依赖。"""


def tool_correctness(actual, expected):
    from deepeval.metrics import ToolCorrectnessMetric
    from deepeval.test_case import LLMTestCase, ToolCall
    case = LLMTestCase(input="Tool sequence", actual_output="Recorded tools",
                       tools_called=[ToolCall(name=n) for n in actual],
                       expected_tools=[ToolCall(name=n) for n in expected])
    return ToolCorrectnessMetric().measure(case)

