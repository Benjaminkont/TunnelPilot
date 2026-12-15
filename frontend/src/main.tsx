import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Network,
  Activity,
  ChartNoAxesCombined,
  Layers3,
  SlidersHorizontal,
  GitBranch,
  Waypoints,
  Settings2,
  RadioTower,
  ScrollText,
  PanelLeft,
  Pause,
  Play,
  Scan,
  ArrowUpRight,
  ArrowDownLeft,
  ShieldCheck,
  HeartPulse,
  Clock3,
  Check,
} from "lucide-react";
import {
  api,
  pools,
  ms,
  speed,
  clock,
  times,
  Modal,
  Status,
  Table,
  Logs,
  errors,
  events,
} from "./common";
import { Plot } from "./charts";
import { Pools, Rules, Weights, System, Compare } from "./settings";
import "./style.css";

const nav = [
  "仪表盘",
  "实时连接",
  "隧道池",
  "隧道实例",
  "分流规则",
  "负载均衡",
  "网络监控",
  "故障诊断",
  "事件日志",
  "系统设置",
];
const icons = [
  Activity,
  Waypoints,
  Layers3,
  RadioTower,
  GitBranch,
  SlidersHorizontal,
  ChartNoAxesCombined,
  HeartPulse,
  ScrollText,
  Settings2,
];
const diagnoses = {
  configuration: "本机路由配置异常",
  target_response: "目标返回服务错误",
  local: "本地网络波动",
  single: "单条隧道异常",
  shared: "共享传输链路异常",
  unknown: "原因未明",
  target_path: "目标站点或访问路径异常",
};
const plots: any[] = [
  ["链路延迟", "ms", ["gateway", "rtt", "socks"]],
  ["实时吞吐", "KB/s", ["rx", "tx"]],
  ["TCP 发送重传", "B", ["retrans"]],
  ["匿名首字节", "ms", ["chat", "control"]],
  ["分池握手", "ms", ["ai", "general"]],
  ["活跃连接", "个", ["flows"]],
  ["网关丢包", "%", ["loss"]],
];
const evidence = {
  config_ok: "配置有效",
  selected: "原代理已选中",
  gateway: "网关延迟",
  socks: "握手耗时",
  failed: "异常实例",
  retrans: "发送重传字节",
  chat_status: "ChatGPT HTTP 状态",
  control: "对照站首字节",
  control_status: "对照站 HTTP 状态",
};
const empty = { points: [], events: [], incidents: [], latest: null };
function App() {
  const [page, to] = useState(0),
    [collapsed, C] = useState(false),
    [status, S] = useState<any>(),
    [metrics, M] = useState<any>(empty),
    [draft, D] = useState<any>(null),
    [review, V] = useState<any>(),
    [busy, B] = useState(false),
    [error, E] = useState(""),
    [notice, N] = useState(""),
    [seconds, R] = useState(900),
    [end, F] = useState(0),
    [flows, L] = useState<any[]>([]),
    [history, H] = useState<any[]>([]),
    [query, Q] = useState(""),
    [detail, U] = useState(""),
    [trace, T] = useState<any[]>([]),
    [incident, I] = useState<any>(),
    [confirm, A] = useState<any>(),
    [versionTick, W] = useState(0),
    [selected, Y] = useState("");
  useEffect(() => {
    T([]);
    if (!detail) return;
    let stopped = false;
    const refresh = () =>
      api("metrics?seconds=900&instance=" + encodeURIComponent(detail))
        .then((d) => {
          if (!stopped) T(d.points);
        })
        .catch(() => {});
    refresh();
    const timer = setInterval(refresh, 4500);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [detail]);
  const config = status && {
    version: status.version,
    pools: status.pools,
    settings: status.settings,
  };
  const current = draft || config;
  const jump = (at) => {
    F(Math.floor(at) + 60);
    R(900);
    to(6);
    I(null);
  };
  useEffect(() => {
    let closed = false,
      timer: any;
    async function poll() {
      try {
        const s = await api("status");
        if (closed) return;
        S(s);
        E("");
        if (page === 1) L(await api("flows"));
        if (page === 9) H(await api("history"));
        if ([0, 3, 6, 7, 8, 9].includes(page)) {
          const m = await api(
            "metrics?seconds=" + seconds + (end ? "&end=" + end : ""),
          );
          if (!closed) M(m);
        }
      } catch (e: any) {
        if (!closed) E(e.message);
      }
      if (!closed) timer = setTimeout(poll, seconds > 3600 ? 10000 : 2500);
    }
    poll();
    return () => {
      closed = true;
      clearTimeout(timer);
    };
  }, [page, seconds, end, versionTick]);
  useEffect(() => {
    let closed = false,
      timer: any,
      ws: WebSocket,
      epoch = "",
      after = 0;
    function open() {
      if (!sessionStorage.session) return;
      ws = new WebSocket(
        "ws://" +
          location.host +
          "/api/v1/events?epoch=" +
          epoch +
          "&after=" +
          after,
        ["tunnelpilot", sessionStorage.session],
      );
      ws.onmessage = (e) => {
        const msg = JSON.parse(e.data);
        epoch = msg.epoch;
        after = msg.after;
        if (
          msg.events.some((x) =>
            [
              "takeover",
              "configuration_applied",
              "configuration_rollback",
              "rebuild",
            ].includes(x.kind),
          )
        )
          W((v) => v + 1);
      };
      ws.onclose = () => {
        if (!closed) timer = setTimeout(open, 5000);
      };
    }
    open();
    return () => {
      closed = true;
      clearTimeout(timer);
      ws?.close();
    };
  }, []);
  useEffect(() => {
    if (!notice) return;
    const id = setTimeout(() => N(""), 6000);
    return () => clearTimeout(id);
  }, [notice]);
  useEffect(() => {
    if (
      status?.latest?.state === "applied" &&
      draft?.version === status.version - 1 &&
      sessionStorage.lastJob === status.latest.id
    ) {
      D(null);
      N("配置已生效 · v" + status.version);
      delete sessionStorage.lastJob;
    }
    if (
      status?.latest?.state === "rolled_back" &&
      sessionStorage.lastJob === status.latest.id
    ) {
      N("已回滚 · " + (errors[status.latest.error] || status.latest.error));
      delete sessionStorage.lastJob;
    }
  }, [status?.latest?.state, status?.version]);
  async function run(fn) {
    B(true);
    try {
      await fn();
      W((v) => v + 1);
    } catch (e: any) {
      N(e.message);
    } finally {
      B(false);
    }
  }
  const submit = () =>
    run(async () => {
      const payload = {
        preview_id: review.preview_id,
        request_id: review.request_id,
      };
      sessionStorage.lastJob = payload.request_id;
      const task = await api("changes/apply", payload);
      V(null);
      if (task.state === "simulated") {
        D(null);
        N("已保存模拟配置");
      } else N("已受理，正在验证隧道");
    });
  if (!status)
    return (
      <main className="start">
        <Network />
        <h1>TunnelPilot</h1>
        {error || "正在连接本地服务…"}
      </main>
    );
  const links = status.instances,
    latest = metrics.latest || {},
    stale = !end && (!latest.at || Date.now() / 1000 - latest.at > 12);
  const active = links.filter(
    (l) => l.state === "healthy" && l.pool !== "standby",
  ).length;
  const standby = links.filter(
    (l) => l.pool === "standby" && l.state === "healthy",
  ).length;

  const degraded = links.some(
    (l) => l.state !== "healthy" && l.state !== "draining",
  );
  const row = links.find((l) => l.generation === detail);
  const filtered = links.filter((l) => !selected || l.pool === selected);
  const settingPatch = (x) =>
    D({ ...current, settings: { ...current.settings, ...x } });
  const table = (
    <section>
      <h2>
        隧道实例 <small>{links.length} 条</small>
        <select
          aria-label="池筛选"
          className="right"
          value={selected}
          onChange={(e) => Y(e.target.value)}
        >
          <option value="">全部业务池</option>
          {Object.keys(pools).map((k) => (
            <option key={k} value={k}>
              {pools[k]}
            </option>
          ))}
        </select>
      </h2>
      <Table
        headers={[
          "实例",
          "当前归属",
          "健康状态",
          "握手",
          "抖动",
          "连接数",
          "下载 / 上传",
          "评分",
        ]}
        rows={filtered.map((l) => [
          <button className="link">{l.id}</button>,
          pools[l.pool],
          <Status value={l.state} />,
          ms(l.ms),
          ms(l.jitter),
          l.connections ?? "—",
          speed(l.rates?.[0]) + " / " + speed(l.rates?.[1]),
          l.scores?.[l.pool] ?? "—",
        ])}
        onRow={(i) => U(filtered[i].generation)}
      />
    </section>
  );
  const incidents = (
    <section>
      <h2>
        故障诊断 <small>点击查看证据</small>
      </h2>
      {metrics.incidents.slice(0, page === 0 ? 5 : 100).map((x) => (
        <button className="log" key={x.id} onClick={() => I(x)}>
          <time>{clock(x.start, true)}</time>
          <b>{diagnoses[x.cause]}</b>
          <span className={x.end ? "" : "warn"}>
            {x.end ? "已恢复" : "未结束"}
          </span>
        </button>
      ))}
      {!metrics.incidents.length && (
        <div className="empty">
          <ShieldCheck />
          {stale ? "暂无采样依据" : "当前没有故障记录"}
        </div>
      )}
    </section>
  );
  const now = Math.floor(Date.now() / 1000);
  const tiles = [
    [
      "主用健康",
      active + " / " + (status.pools.ai + status.pools.general),
      Network,
    ],
    ["热备待命", standby + " / " + status.pools.standby, ShieldCheck],
    ["活跃连接", latest.flows ?? "—", Waypoints],
    ["下载速率", speed(latest.rx), ArrowDownLeft],
    ["上传速率", speed(latest.tx), ArrowUpRight],
    ["握手均值", ms(latest.socks), Activity],
  ] as const;
  return (
    <>
      <div className={"shell " + (collapsed ? "collapse" : "")}>
        <aside>
          <div className="brand">
            <span>
              <Network />
            </span>
            TunnelPilot
          </div>
          {nav.map((name, i) => {
            const Icon = icons[i];
            return (
              <div key={name}>
                {[0, 2, 6, 9].includes(i) && (
                  <div className="group">
                    {
                      {
                        0: "运行概览",
                        2: "隧道管理",
                        6: "监控诊断",
                        9: "系统管理",
                      }[i]
                    }
                  </div>
                )}
                <button
                  className={page === i ? "nav active" : "nav"}
                  title={name}
                  onClick={() => {
                    to(i);
                    Q("");
                    U("");
                    window.scrollTo(0, 0);
                  }}
                >
                  <Icon />
                  <span>{name}</span>
                </button>
              </div>
            );
          })}
          <div className="foot">
            <i /> 本地控制台 <small>v{status.version}</small>
          </div>
        </aside>
        <main>
          <header>
            <button
              className="icon"
              title="收起导航"
              onClick={() => C(!collapsed)}
            >
              <PanelLeft />
            </button>
            <span className="crumb">工作区　/　{nav[page]}</span>
            <div className="right toolbar">
              <Status
                value={
                  error
                    ? "连接中断"
                    : status.mode === "simulation"
                      ? "simulated"
                      : degraded
                        ? "degraded"
                        : "healthy"
                }
              />
              <small>
                {status.entry ? "127.0.0.1:" + status.entry : "独立运行"}
              </small>
              {status.latest?.state === "staging" && (
                <b className="warn">变更中…</b>
              )}
              {draft && <button onClick={() => D(null)}>撤销草稿</button>}
              <button
                className={draft ? "primary" : ""}
                disabled={
                  !draft ||
                  busy ||
                  !!error ||
                  status.latest?.state === "staging"
                }
                onClick={() =>
                  run(async () =>
                    V({
                      ...(await api("changes/preview", current)),
                      request_id: crypto.randomUUID(),
                    }),
                  )
                }
              >
                <Check />
                {draft ? "预览变更" : "已同步"}
              </button>
            </div>
          </header>
          <article>
            {error && (
              <div className="alert">
                {error} · 以下为最后一次成功读取的数据
              </div>
            )}
            <div className="title">
              <h1>{nav[page]}</h1>
              {[0, 6].includes(page) && (
                <div className="toolbar">
                  <small>
                    <Clock3 />
                    {clock(latest.at)}
                  </small>
                  <select
                    aria-label="时间范围"
                    value={seconds}
                    onChange={(e) => R(+e.target.value)}
                  >
                    {Object.keys(times).map((k) => (
                      <option value={k} key={k}>
                        {times[k]}
                      </option>
                    ))}
                  </select>
                  <button onClick={() => F(end ? 0 : now)}>
                    {end ? <Play /> : <Pause />}
                    {end ? "返回实时" : "暂停"}
                  </button>
                  <button
                    className="icon"
                    title="全屏"
                    onClick={() =>
                      document.fullscreenElement
                        ? document.exitFullscreen()
                        : document.documentElement.requestFullscreen()
                    }
                  >
                    <Scan />
                  </button>
                </div>
              )}
            </div>
            {[0, 6].includes(page) && (
              <>
                {(stale || !status.monitor_recent || end > 0) && (
                  <div className="alert">
                    {end
                      ? "历史视图截至 " +
                        clock(end, true) +
                        "，实例表显示当前状态"
                      : !status.monitor_recent
                        ? "监控心跳过期，检查采集进程"
                        : "暂无新采样，请检查数据时间"}
                  </div>
                )}
                <div className="tiles">
                  {tiles.map(([k, v, Icon]) => (
                    <section key={k}>
                      <small>
                        <Icon />
                        {k}
                      </small>
                      <strong>{v}</strong>
                    </section>
                  ))}
                </div>
                <div className="plots">
                  {plots
                    .slice(0, page === 0 ? 4 : 7)
                    .map(([title, unit, keys]) => (
                      <Plot
                        key={title}
                        {...{
                          title,
                          unit,
                          keys,
                          data: metrics.points,
                          windowSize: seconds,
                          end,
                          events: metrics.events,
                        }}
                      />
                    ))}
                </div>
                <div className="subline">
                  匿名探测　ChatGPT {latest.chat_status ?? "—"}　·　对照站{" "}
                  {latest.control_status ?? "—"}　·　{clock(latest.site_at)}
                  　　Ctrl + 滚轮缩放曲线
                </div>
                {table}
                <div className="plots">
                  {incidents}
                  <Logs small jump={jump} data={metrics.events} />
                </div>
              </>
            )}
            {page === 1 && (
              <section>
                <h2>
                  正在转发 <small>{flows.length}</small>
                  <input
                    className="right"
                    placeholder="搜索应用、域名、池或实例"
                    value={query}
                    onChange={(e) => Q(e.target.value)}
                  />
                </h2>
                <Table
                  headers={[
                    "应用",
                    "域名",
                    "池",
                    "实例",
                    "规则",
                    "时长",
                    "下载",
                    "上传",
                  ]}
                  rows={flows
                    .filter((f) =>
                      [f.process || "未识别", f.host, pools[f.pool], f.instance]
                        .join(" ")
                        .toLowerCase()
                        .includes(query.toLowerCase()),
                    )
                    .map((f) => [
                      f.process || "未识别",
                      f.host,
                      pools[f.pool],
                      f.instance,
                      f.reason,
                      Math.floor(now - f.at) + " s",
                      Math.round(f.rx / 1024) + " KB",
                      Math.round(f.tx / 1024) + " KB",
                    ])}
                />
              </section>
            )}
            {page === 2 && <Pools draft={current} change={D} status={status} />}
            {page === 3 && table}
            {page === 4 && (
              <Rules draft={current} settings={settingPatch} status={status} />
            )}
            {page === 5 && (
              <Weights
                draft={current}
                settings={settingPatch}
                status={status}
              />
            )}
            {page === 7 && incidents}
            {page === 8 && <Logs data={metrics.events} jump={jump} />}
            {page === 9 && (
              <System status={status} revisions={history} restore={D} />
            )}
          </article>
        </main>
      </div>
      {row && (
        <Modal title={row.id} close={() => U("")}>
          <div className="pad">
            <Status value={row.state} />
            <p>
              SSH PID {row.pid ?? "—"}　端口 {row.port ?? "—"}　运行{" "}
              {row.age ?? "—"} 秒
            </p>
            <p>
              当前服务{" "}
              {(row.serving || []).map((p) => pools[p]).join("、") || "无连接"}{" "}
              · {row.connections} 个连接
            </p>
            <p>
              AI 评分 {row.scores?.ai ?? "—"}　普通评分{" "}
              {row.scores?.general ?? "—"}　连续失败 {row.failures ?? "—"}
            </p>
            <p>
              TCP RTT{" "}
              {ms(
                latest.links?.find((l) => l.generation === row.generation)?.rtt,
              )}
              　重传增量{" "}
              {latest.links?.find((l) => l.generation === row.generation)
                ?.retrans ?? "—"}{" "}
              B
            </p>
            <Plot
              title="此代实例 · 最近 15 分钟"
              unit="ms"
              keys={["socks", "rtt"]}
              data={trace}
              windowSize={900}
              end={0}
              events={metrics.events.filter(
                (e) => e.instance === row.id || e.previous === row.id,
              )}
            />
            <Plot
              title="收发速率"
              unit="KB/s"
              keys={["rx", "tx"]}
              data={trace}
              windowSize={900}
              end={0}
              events={[]}
            />
            <p>最近事件</p>
            {metrics.events
              .filter((e) => e.instance === row.id || e.previous === row.id)
              .slice(0, 4)
              .map((e) => (
                <p key={e.at}>
                  {clock(e.at, true)} · {events[e.kind] || e.kind}
                </p>
              ))}
            {row.state !== "simulated" && (
              <button
                onClick={() =>
                  A({
                    id: row.id,
                    generation: row.generation,
                    count: row.connections,
                    action: row.state === "draining" ? "force" : "rebuild",
                    confirm: true,
                  })
                }
              >
                {row.state === "draining" ? "强制退出" : "重建此隧道"}
              </button>
            )}
          </div>
        </Modal>
      )}
      {confirm && (
        <Modal title="确认实例操作" close={() => A(null)}>
          <div className="pad">
            <p>
              {confirm.id} · {confirm.count} 个连接。
              {confirm.action === "force"
                ? "这些连接会立即断开。"
                : "新实例通过检查后旧连接自然结束。"}
            </p>
            <button
              onClick={() =>
                run(async () => {
                  await api("instances/action", confirm);
                  A(null);
                  U("");
                  N("已受理");
                })
              }
            >
              确认执行
            </button>
          </div>
        </Modal>
      )}
      {incident && (
        <Modal title={diagnoses[incident.cause]} close={() => I(null)}>
          <div className="pad">
            <p>
              置信度：
              {
                { low: "低", medium: "中", high: "高" }[incident.confidence]
              } · {clock(incident.start, true)} — {clock(incident.end, true)}
            </p>
            {incident.evidence.keys.map((k) => (
              <p key={k}>
                {evidence[k] || k}　
                {String(incident.evidence.sample[k] ?? "异常")}
              </p>
            ))}
            <p>同一出口的探测不能独立确认官方服务故障。</p>
            <button onClick={() => jump(incident.start)}>查看对应曲线</button>
          </div>
        </Modal>
      )}
      {review && (
        <Compare
          review={review}
          close={() => V(null)}
          submit={submit}
          busy={busy}
        />
      )}
      {notice && (
        <div className="toast" role="status">
          {notice}
        </div>
      )}
    </>
  );
}

async function start() {
  const root = createRoot(document.getElementById("root")!);
  if (location.hash) {
    const ticket = location.hash.slice(1);
    history.replaceState(null, "", location.pathname);
    try {
      sessionStorage.session = (await api("session", { ticket })).session;
    } catch (e: any) {
      root.render(<main className="start">{e.message}</main>);
      return;
    }
  }
  root.render(<App />);
}
start();
