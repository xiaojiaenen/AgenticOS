"""数据分析工具 — 对查询结果进行自然语言分析。"""

from __future__ import annotations

import json
from typing import Any

from app.services.agent.native.tool_registry import ToolRegistry


def register_data_analysis_tools(registry: ToolRegistry) -> None:
    @registry.tool(display_name="数据分析")
    async def analyze_data(
        data: str,
        analysis_type: str = "summary",
        column: str = "",
    ) -> str:
        """对数据进行统计分析。支持常用分析操作，无需写代码。

        分析类型 (analysis_type)：
        - summary: 数据概览（行数、列数、每列统计）
        - describe: 数值列统计（均值、中位数、最大最小值）
        - top: 按指定列降序取前 10（需指定 column）
        - bottom: 按指定列升序取前 10（需指定 column）
        - group_sum: 按第一列分组，对数值列求和
        - group_count: 按第一列分组，计数
        - null_check: 检查空值
        - correlation: 数值列相关性分析
        - trend: 按顺序分析数值列趋势（增/减/波动）

        参数：
        - data: JSON 数组字符串、CSV 文本，或 Markdown 表格文本。
          上传的 Excel/CSV 文件**先用 load_data_file(path=...) 读取**
          （输出 JSON/CSV，保留数值精度），把结果传给本工具；
          不要把 Excel/CSV 用 file_to_md 转成 Markdown 再分析（会丢精度/公式）。
          例：'[{"部门":"销售","金额":100},{"部门":"技术","金额":200}]' 
        - analysis_type: 分析类型（上面列表中的一个）
        - column: 用于 top/bottom 排序的列名
        """
        # 复用统一的数据解析：支持 JSON 数组、Markdown 表格（markitdown 对
        # xlsx 的输出）和 CSV 文本，数字列仍会被 pandas 推断为数值类型。
        try:
            from app.tools.dataframe_tools import _data_to_dataframe

            df = _data_to_dataframe(data)
        except Exception as e:
            return json.dumps(
                {"error": f"data 解析失败（需要 JSON 数组 / Markdown 表格 / CSV）：{e}"},
                ensure_ascii=False,
            )

        if df.empty:
            return json.dumps({"error": "data 不能为空"}, ensure_ascii=False)

        result = _run_analysis(df, analysis_type, column)
        # pandas 的 NaN / ±Inf 不是合法 JSON（Python json 会写出裸 NaN，
        # 严格解析器如 JS JSON.parse 直接抛错）。返回前递归归一成 null，
        # 保证工具输出永远是可被 LLM / 前端解析的 JSON。
        return json.dumps(_json_safe(result), ensure_ascii=False, default=str, allow_nan=False)


def _json_safe(value: Any) -> Any:
    """递归把 NaN / ±Inf / numpy 标量归一成 JSON 安全值。"""
    import math

    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    # numpy 标量（np.int64 / np.float64 / np.bool_ 等）转成 Python 原生类型
    if hasattr(value, "item") and callable(getattr(value, "item", None)):
        try:
            return _json_safe(value.item())
        except (ValueError, TypeError):
            pass
    return value


def _run_analysis(df, analysis_type: str, column: str) -> dict[str, Any]:
    """执行分析并返回结构化结果。"""

    try:
        if analysis_type == "summary":
            return _summary(df)
        elif analysis_type == "describe":
            return _describe(df)
        elif analysis_type == "top":
            return _top_n(df, column, ascending=False)
        elif analysis_type == "bottom":
            return _top_n(df, column, ascending=True)
        elif analysis_type == "group_sum":
            return _group_agg(df, "sum")
        elif analysis_type == "group_count":
            return _group_agg(df, "count")
        elif analysis_type == "null_check":
            return _null_check(df)
        elif analysis_type == "correlation":
            return _correlation(df)
        elif analysis_type == "trend":
            return _trend(df)
        else:
            return {"error": f"不支持的分析类型: {analysis_type}"}
    except Exception as e:
        return {"error": f"分析失败: {e}"}


def _summary(df) -> dict:
    """数据概览"""
    numeric_cols = df.select_dtypes(include=["number"]).columns.tolist()
    info = {
        "行数": len(df),
        "列数": len(df.columns),
        "列名": df.columns.tolist(),
        "数值列": numeric_cols,
        "文本列": df.select_dtypes(include=["object", "string"]).columns.tolist(),
    }
    # 前 5 行预览
    info["前5行"] = df.head(5).to_dict(orient="records")
    return info


def _describe(df) -> dict:
    """数值列统计"""
    desc = df.describe().to_dict()
    # 简化输出
    result = {}
    for col, stats in desc.items():
        result[col] = {k: round(v, 2) if isinstance(v, float) else v for k, v in stats.items()}
    return {"统计": result}


def _top_n(df, column: str, ascending: bool = False) -> dict:
    """Top/Bottom N"""
    if not column:
        # 自动选第一个数值列
        numeric_cols = df.select_dtypes(include=["number"]).columns
        if len(numeric_cols) == 0:
            return {"error": "没有数值列可用于排序"}
        column = numeric_cols[0]

    if column not in df.columns:
        return {"error": f"列 '{column}' 不存在，可用列: {df.columns.tolist()}"}

    sorted_df = df.sort_values(column, ascending=ascending).head(10)
    direction = "升序" if ascending else "降序"
    return {
        "排序列": column,
        "方向": direction,
        "结果": sorted_df.to_dict(orient="records"),
    }


def _group_agg(df, agg_func: str) -> dict:
    """分组聚合"""
    cols = df.columns.tolist()
    if len(cols) < 2:
        return {"error": "至少需要 2 列（分组列 + 数值列）"}

    group_col = cols[0]
    numeric_cols = df.select_dtypes(include=["number"]).columns.tolist()

    if not numeric_cols:
        # 尝试计数
        result = df.groupby(group_col).size().reset_index(name="count")
        return {"分组列": group_col, "聚合": "count", "结果": result.to_dict(orient="records")}

    result = df.groupby(group_col)[numeric_cols].agg(agg_func).reset_index()
    return {"分组列": group_col, "聚合": agg_func, "结果": result.to_dict(orient="records")}


def _null_check(df) -> dict:
    """空值检查"""
    null_counts = df.isnull().sum()
    total = len(df)
    result = {}
    for col in df.columns:
        count = int(null_counts[col])
        if count > 0:
            result[col] = {"空值数": count, "占比": f"{count/total*100:.1f}%"}

    if not result:
        return {"message": "没有空值"}
    return {"空值统计": result}


def _correlation(df) -> dict:
    """相关性分析"""
    numeric_df = df.select_dtypes(include=["number"])
    if len(numeric_df.columns) < 2:
        return {"error": "至少需要 2 个数值列"}

    corr = numeric_df.corr()
    # 找出高相关性的列对
    high_corr = []
    for i in range(len(corr.columns)):
        for j in range(i + 1, len(corr.columns)):
            val = corr.iloc[i, j]
            if abs(val) > 0.5:
                high_corr.append({
                    "列1": corr.columns[i],
                    "列2": corr.columns[j],
                    "相关系数": round(val, 3),
                    "关系": "强正相关" if val > 0.7 else "正相关" if val > 0.5 else "强负相关" if val < -0.7 else "负相关",
                })

    return {
        "相关性矩阵": {col: {k: round(v, 3) for k, v in row.items()} for col, row in corr.to_dict().items()},
        "显著相关": high_corr,
    }


def _trend(df) -> dict:
    """趋势分析"""
    numeric_cols = df.select_dtypes(include=["number"]).columns.tolist()
    if not numeric_cols:
        return {"error": "没有数值列"}

    trends = {}
    for col in numeric_cols:
        values = df[col].dropna().tolist()
        if len(values) < 2:
            trends[col] = "数据不足"
            continue

        first = values[0]
        last = values[-1]
        change = last - first
        pct = (change / first * 100) if first != 0 else 0

        # 判断趋势
        increasing = sum(1 for i in range(1, len(values)) if values[i] > values[i-1])
        decreasing = sum(1 for i in range(1, len(values)) if values[i] < values[i-1])
        total = len(values) - 1

        if increasing > total * 0.7:
            direction = "持续上升"
        elif decreasing > total * 0.7:
            direction = "持续下降"
        elif abs(pct) < 5:
            direction = "基本持平"
        else:
            direction = "波动"

        trends[col] = {
            "趋势": direction,
            "起始值": first,
            "结束值": last,
            "变化量": round(change, 2),
            "变化率": f"{pct:.1f}%",
            "最大值": max(values),
            "最小值": min(values),
        }

    return {"趋势分析": trends}
