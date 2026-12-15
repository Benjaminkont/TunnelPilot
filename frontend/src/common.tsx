import React, { useEffect, useState } from "react";
export const pools = {
  ai: "AI 主用",
  general: "普通主用",
  standby: "共享热备",
};
export const labels = {
  healthy: "健康",
  down: "不可用",
  degraded: "降级",
  warming: "预热中",
  draining: "退出中",
  rebuilding: "重建中",
  simulated: "模拟",
};
export const times = {
  900: "15 分钟",
  3600: "1 小时",
  21600: "6 小时",
  86400: "24 小时",
  604800: "7 天",
  2592000: "30 天",
};
export const kinds = {
  domain: "精确域名",
  suffix: "域名后缀",
  keyword: "域名关键词",
  process: "应用进程",
};
export const defaults = {
  ai: [35, 20, 25, 10, 10],
  general: [15, 10, 20, 25, 30],
};
export const clock = (t: number, full = false) =>
  t
    ? new Date(t * 1000).toLocaleString("zh-CN", {
        month: full ? "2-digit" : undefined,
        day: full ? "2-digit" : undefined,
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      })
    : "—";
export const speed = (n?: number) =>
  n == null
    ? "—"
    : n >= 1048576
      ? (n / 1048576).toFixed(2) + " MB/s"
      : (n / 1024).toFixed(1) + " KB/s";
export const ms = (n?: number) => (n == null ? "—" : n + " ms");
export const events = {
  handoff: "入口交接完成",
  cc_switch_502: "Codex 上游 502",
  warmup_failed: "预热失败",
  core_started: "核心已启动",
  ready: "隧道已就绪",
  takeover: "热备接管",
  borrow: "跨池借用",
  independent: "恢复独立分配",
  probe_timeout: "握手探测超时",
  configuration_applied: "配置已应用",
  configuration_rollback: "配置回滚",
  retired: "实例已退出",
  forced: "强制退出",
  draining: "等待连接结束",
  rebuild: "启动重建",
  rebuild_failed: "重建失败",
  network: "网络状态变化",
  connect_failed: "后端连接失败",
  route_simulated: "规则试算",
};
export const errors = {
  busy: "正在执行其他变更",
  stale_version: "配置版本已变化，请重新加载当前配置",
  core_unavailable: "核心服务不可用",
  forbidden: "会话已失效，请重新打开控制台",
  preview_expired: "预览已过期，请重新预览",
  capacity_limit: "超出当前运行环境的容量限制",
  instance_changed: "实例或连接数已变化，请重新确认",
  invalid_message: "设置格式不正确",
  warmup_failed: "新增隧道无法通过健康检查",
  expired: "打开链接已过期，请重新启动控制台",
};
export async function api(path: string, body?: any) {
  const r = await fetch("/api/v1/" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: {
      Authorization: "Session " + sessionStorage.session,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  const d = await r.json();
  if (!r.ok)
    throw Error(
      errors[d.error] ||
        d.error ||
        (r.status === 422 ? "检查输入范围、规则和权重总和" : "接口暂时不可用"),
    );
  return d;
}
export function Modal({
  title,
  close,
  children,
}: {
  title: string;
  close: () => void;
  children: React.ReactNode;
}) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [close]);
  return (
    <div className="overlay" onMouseDown={close}>
      <section
        role="dialog"
        aria-modal="true"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <h2>
          {title}
          <button aria-label="关闭" onClick={close}>
            ×
          </button>
        </h2>
        {children}
      </section>
    </div>
  );
}
export function Table({
  headers,
  rows,
  onRow,
}: {
  headers: string[];
  rows: any[][];
  onRow?: (i: number) => void;
}) {
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {headers.map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr
              key={i}
              className={onRow ? "clickable" : ""}
              onClick={() => onRow?.(i)}
            >
              {row.map((cell, j) => (
                <td key={j}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length === 0 && <div className="empty">暂无符合条件的数据</div>}
    </div>
  );
}
export function Status({ value }) {
  return (
    <span className={"tag " + value}>
      <i />
      {labels[value] || value}
    </span>
  );
}
export function Logs({ data, jump, small = false }) {
  const [filter, set] = useState("");
  const rows = data
    .filter((e) => !filter || filter === e.kind)
    .slice(0, small ? 6 : 250);
  return (
    <section>
      <h2>
        事件时间轴
        {!small && (
          <select value={filter} onChange={(e) => set(e.target.value)}>
            <option value="">全部事件</option>
            {[...new Set<string>(data.map((e) => e.kind))].map((k) => (
              <option key={k} value={k}>
                {events[k] || k}
              </option>
            ))}
          </select>
        )}
      </h2>
      {rows.map((e) => (
        <button
          className="log"
          key={e.at + "-" + e.seq}
          onClick={() => jump(e.at)}
        >
          <time>{clock(e.at, !small)}</time>
          <b>{events[e.kind] || e.kind}</b>
          <span>
            {[
              e.previous,
              e.instance,
              e.reason,
              e.pool && pools[e.pool],
              e.version && "v" + e.version,
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </button>
      ))}
      {!rows.length && <div className="empty">当前没有事件</div>}
    </section>
  );
}
