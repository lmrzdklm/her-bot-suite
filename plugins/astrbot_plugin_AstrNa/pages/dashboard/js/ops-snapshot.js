/**
 * 运营快照（只读）文案格式化纯函数。
 * 输入后端 dashboard/ops 响应（或 null/异常值），输出要显示的文字行。
 */

const NO_DATA = "暂无数据";

function numberOrZero(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
}

function formatCostLine(cost) {
  if (!cost || typeof cost !== "object") return `成本预算: ${NO_DATA}`;
  if (cost.exceeded) {
    const dim = typeof cost.dim === "string" && cost.dim.trim() ? cost.dim.trim() : "未知";
    return `成本预算: 超限(${dim})`;
  }
  return "成本预算: 正常";
}

function formatRecallLine(recall) {
  if (!recall || typeof recall !== "object") return `近7天召回: ${NO_DATA}`;
  const rows = numberOrZero(recall.rows);
  const used = numberOrZero(recall.used);
  const tokens = numberOrZero(recall.tokens);
  return `近7天召回 ${rows} 次，命中 ${used} 次，耗 ${tokens} token`;
}

function formatTodayLine(recall) {
  if (!recall || typeof recall !== "object") return `今日长记忆调用: ${NO_DATA}`;
  return `今日长记忆调用 ${numberOrZero(recall.today_calls)} 次`;
}

/** 把运营快照响应整理成面板上的几行文字；完全读不到时只返回“暂无数据”。 */
export function formatOpsLines(ops) {
  if (!ops || typeof ops !== "object") return [NO_DATA];
  const hasCost = Boolean(ops.cost && typeof ops.cost === "object");
  const hasRecall = Boolean(ops.recall && typeof ops.recall === "object");
  if (!hasCost && !hasRecall) return [NO_DATA];
  return [
    formatCostLine(ops.cost),
    formatRecallLine(ops.recall),
    formatTodayLine(ops.recall),
  ];
}
