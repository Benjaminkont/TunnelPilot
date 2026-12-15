import { useState } from "react";
import {
  api,
  clock,
  defaults,
  kinds,
  Modal,
  pools,
  Status,
  Table,
  ms,
} from "./common";
import { Plus, Trash2, RotateCcw, Equal } from "lucide-react";

export function Pools({ draft, change, status }) {
  const presets = [
    ["轻量", 1, 1, 1],
    ["均衡", 2, 2, 1],
    ["高可用", 2, 2, 2],
  ];
  const count = Object.values<number>(draft.pools).reduce((a, b) => a + b, 0);
  return (
    <>
      <section>
        <h2>
          规模预设 <small>AI / 普通 / 热备</small>
        </h2>
        <div className="pad presets">
          {presets.map(([name, ai, general, standby]) => (
            <button
              className={
                draft.pools.ai === ai &&
                draft.pools.general === general &&
                draft.pools.standby === standby
                  ? "selected"
                  : ""
              }
              key={name}
              onClick={() =>
                change({ ...draft, pools: { ai, general, standby } })
              }
            >
              {name}
              <strong>
                {ai} / {general} / {standby}
              </strong>
            </button>
          ))}
        </div>
      </section>
      <section>
        <h2>
          自定义容量 <small>目标共 {count} 条</small>
        </h2>
        {Object.keys(pools).map((p) => {
          const links = status.instances.filter(
            (x) => x.pool === p && x.state !== "draining",
          );
          return (
            <div key={p} className="setting">
              <div>
                <b>{pools[p]}</b>
                <p>
                  已配置 {status.pools[p]} 条 · 健康{" "}
                  {links.filter((l) => l.state === "healthy").length} 条 ·{" "}
                  {links.reduce((a, l) => a + (l.connections || 0), 0)} 个连接
                </p>
              </div>
              <div className="bar">
                {links.map((l) => (
                  <i
                    key={l.id}
                    className={l.state}
                    title={l.id + " " + l.state}
                  />
                ))}
              </div>
              <input
                aria-label={pools[p]}
                type="number"
                min={1}
                max={32}
                value={draft.pools[p]}
                onChange={(e) =>
                  change({
                    ...draft,
                    pools: { ...draft.pools, [p]: +e.target.value },
                  })
                }
              />
            </div>
          );
        })}
        <p className="pad">
          每池至少配置一条。先预热新增隧道，再停止向待退出实例分配新连接。已有连接自然结束后释放资源。
        </p>
      </section>
    </>
  );
}

export function Rules({ draft, settings, status }) {
  const [edit, set] = useState<any>(null),
    [host, H] = useState("chatgpt.com"),
    [process, P] = useState("Chrome"),
    [test, T] = useState("");
  const rules = draft.settings.rules;
  function editRule(index, rule) {
    set({ index, rule });
  }
  function update(key, val) {
    set({ ...edit, rule: { ...edit.rule, [key]: val } });
  }
  function save() {
    const next = rules.slice();
    next[edit.index] = edit.rule;
    settings({ rules: next });
    set(null);
  }
  return (
    <>
      <section>
        <h2>内置 AI 保护</h2>
        <div className="pad toolbar">
          <code>chatgpt.com</code>
          <code>openai.com</code>
          <code>Codex</code>
          <small>含子域名 · 默认优先</small>
        </div>
      </section>
      <section>
        <h2>
          自定义规则 <small>按列表顺序匹配</small>
          <button
            className="right"
            onClick={() =>
              editRule(rules.length, {
                kind: "domain",
                value: "",
                pool: "ai",
                override: false,
                enabled: true,
              })
            }
          >
            <Plus />
            添加规则
          </button>
        </h2>
        <Table
          headers={["状态", "匹配方式", "内容", "目标池", "覆盖内置", "操作"]}
          rows={rules.map((r, i) => [
            <input
              type="checkbox"
              checked={r.enabled}
              onChange={() =>
                settings({
                  rules: rules.map((x, j) =>
                    i === j ? { ...x, enabled: !r.enabled } : x,
                  ),
                })
              }
            />,
            kinds[r.kind],
            r.value,
            pools[r.pool],
            r.override ? "是" : "否",
            <div className="toolbar">
              <button onClick={() => editRule(i, r)}>编辑</button>
              <button
                title="删除规则"
                onClick={() =>
                  settings({ rules: rules.filter((_, j) => j !== i) })
                }
              >
                <Trash2 />
              </button>
            </div>,
          ])}
        />
        <p className="pad">
          进程分类入口：
          {status.processes.join("、") ||
            "尚未接入。真实连接缺少进程时只按域名判断。"}
        </p>
      </section>
      <section>
        <h2>试算草稿</h2>
        <div className="pad toolbar">
          <input
            aria-label="目标域名"
            value={host}
            onChange={(e) => H(e.target.value)}
          />
          <input
            aria-label="进程名"
            placeholder="应用进程（可选）"
            value={process}
            onChange={(e) => P(e.target.value)}
          />
          <button
            onClick={async () => {
              try {
                const r = await api("routes/preview", {
                  host,
                  process: process || null,
                  rules,
                });
                T(pools[r.pool] + " · " + r.reason);
              } catch (e: any) {
                T(e.message);
              }
            }}
          >
            测试匹配
          </button>
          <b>{test}</b>
        </div>
      </section>
      {edit && (
        <Modal title="编辑规则" close={() => set(null)}>
          <div className="pad form">
            <select
              value={edit.rule.kind}
              onChange={(e) => update("kind", e.target.value)}
            >
              {Object.keys(kinds).map((k) => (
                <option value={k} key={k}>
                  {kinds[k]}
                </option>
              ))}
            </select>
            <input
              autoFocus
              placeholder="匹配内容"
              value={edit.rule.value}
              onChange={(e) => update("value", e.target.value)}
            />
            <select
              value={edit.rule.pool}
              onChange={(e) => update("pool", e.target.value)}
            >
              <option value="ai">AI 主用</option>
              <option value="general">普通主用</option>
            </select>
            <label>
              <input
                type="checkbox"
                checked={edit.rule.override}
                onChange={(e) => update("override", e.target.checked)}
              />{" "}
              覆盖内置规则
            </label>
            <button
              className="primary"
              disabled={!edit.rule.value.trim()}
              onClick={save}
            >
              保存草稿
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}

export function Weights({ draft, settings, status }) {
  const [pool, S] = useState("ai"),
    weights = draft.settings.weights[pool];
  function update(v) {
    settings({ weights: { ...draft.settings.weights, [pool]: v } });
  }
  const total = weights.reduce((a, b) => a + b, 0);
  function score(l) {
    const costs = [
      (l.ms ?? 500) / 1000,
      (l.jitter ?? 200) / 400,
      l.failureRate ?? 0.5,
      (l.connections || 0) / 32,
      (l.rates || [0, 0]).reduce((a, b) => a + b, 0) / 8388608,
    ];
    return (
      100 - weights.reduce((a, w, i) => a + w * Math.min(1, costs[i]), 0)
    ).toFixed(2);
  }
  return (
    <>
      <section>
        <h2>
          <select
            aria-label="业务池"
            value={pool}
            onChange={(e) => S(e.target.value)}
          >
            <option value="ai">AI 主用</option>
            <option value="general">普通主用</option>
          </select>
          评分权重{" "}
          <small className={total !== 100 ? "warn" : ""}>合计 {total}%</small>
          <button className="right" onClick={() => update(defaults[pool])}>
            <RotateCcw />
            恢复默认
          </button>
        </h2>
        {["延迟", "延迟波动", "近期失败率", "活跃连接", "实时流量"].map(
          (k, i) => (
            <div key={k} className="setting">
              <b>{k}</b>
              <input
                aria-label={k}
                type="range"
                min={0}
                max={100}
                value={weights[i]}
                onChange={(e) =>
                  update(weights.map((w, j) => (i === j ? +e.target.value : w)))
                }
              />
              <strong>{weights[i]}%</strong>
            </div>
          ),
        )}
      </section>
      <section>
        <h2>
          权重试算 <small>健康实例 · 不改变选路</small>
        </h2>
        <Table
          headers={["隧道", "延迟", "当前评分", "预计评分"]}
          rows={status.instances
            .filter((l) => l.pool === pool && l.state === "healthy")
            .map((l) => [
              l.id,
              ms(l.ms),
              l.scores[pool],
              total === 100 ? score(l) : "合计须为 100%",
            ])}
        />
      </section>
    </>
  );
}

export function System({ status, revisions, restore }) {
  return (
    <>
      <section>
        <h2>
          本机服务 <small>配置 v{status.version}</small>
        </h2>
        {["核心引擎", "管理接口", "监控采集"].map((name, i) => (
          <div className="setting" key={name}>
            <b>{name}</b>
            <Status
              value={i === 2 && !status.monitor_recent ? "心跳过期" : "healthy"}
            />
          </div>
        ))}
        <div className="setting">
          <b>数据保存</b>
          <span>原始 7 天 · 趋势 30 天 · 事件 90 天</span>
        </div>
        <div className="setting">
          <b>当前入口</b>
          <code>{status.entry ? "127.0.0.1:" + status.entry : "模拟"}</code>
        </div>
      </section>
      <section>
        <h2>
          历史配置 <small>恢复后先进入草稿</small>
        </h2>
        <Table
          headers={["版本", "AI / 普通 / 热备", "规则数", "操作"]}
          rows={revisions
            .slice()
            .reverse()
            .map((r) => [
              "v" + r.version,
              Object.values(r.pools).join(" / "),
              r.settings.rules.length,
              <button
                onClick={() => restore({ ...r, version: status.version })}
              >
                恢复到草稿
              </button>,
            ])}
        />
      </section>
    </>
  );
}

export function Compare({ review, close, submit, busy }) {
  const d = review;
  return (
    <Modal title="预览变更" close={close}>
      <div className="pad">
        <p>
          依据 v{d.version} · 预计峰值 {d.peak} 条隧道 · 缩容涉及池内{" "}
          {d.connections} 个连接
        </p>
        <Table
          headers={["配置", "当前", "应用后"]}
          rows={[
            ...Object.keys(pools).map((p) => [
              pools[p],
              d.before[p],
              d.after[p],
            ]),
            ...["ai", "general"].map((p) => [
              pools[p] + "权重",
              d.before_settings.weights[p].join("/"),
              d.after_settings.weights[p].join("/"),
            ]),
          ]}
        />
        {JSON.stringify(d.before_settings.rules) !==
          JSON.stringify(d.after_settings.rules) && (
          <>
            <h3>规则变更</h3>
            {["before_settings", "after_settings"].map((k) => (
              <div key={k}>
                <small>{k.startsWith("before") ? "当前" : "应用后"}</small>
                {d[k].rules.map((r, i) => (
                  <p key={i}>
                    {r.enabled ? "启用" : "停用"} · {kinds[r.kind]} {r.value} →{" "}
                    {pools[r.pool]} {r.override ? " · 覆盖内置" : ""}
                  </p>
                ))}
              </div>
            ))}
          </>
        )}
        <p>
          {d.mode === "simulation"
            ? "此操作仅保存模拟配置。"
            : "预热失败将保留上一版，已建立的连接继续使用原路径。"}
        </p>
        <div className="toolbar">
          <button onClick={close}>返回</button>
          <button disabled={busy} className="primary right" onClick={submit}>
            确认应用
          </button>
        </div>
      </div>
    </Modal>
  );
}
