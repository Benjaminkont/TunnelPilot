import { useState, useRef, useEffect } from "react";
import { Maximize2, Minimize2 } from "lucide-react";
import * as echarts from "echarts/core";
import { LineChart } from "echarts/charts";
import {
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  MarkLineComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { clock } from "./common";
echarts.use([
  LineChart,
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  MarkLineComponent,
  CanvasRenderer,
]);
const tracks = {
  gateway: ["物理网关", "#57d5c1"],
  rtt: ["公网 RTT", "#91a4ff"],
  socks: ["SOCKS", "#efbf6e"],
  ai: ["AI 池", "#9e99ff"],
  general: ["普通池", "#4fcac2"],
  rx: ["下载", "#60cfc4"],
  tx: ["上传", "#9189fc"],
  retrans: ["重传增量", "#ffaf70"],
  chat: ["ChatGPT", "#64d6a4"],
  control: ["对照站点", "#81a7ff"],
  flows: ["活跃连接", "#89aaff"],
  loss: ["网关丢包", "#f58b99"],
};
export function Plot({ title, unit, keys, data, windowSize, end, events }) {
  const el = useRef<HTMLDivElement>(null);
  const instance = useRef<echarts.ECharts | null>(null);
  const [full, toggle] = useState(false);
  useEffect(() => {
    const c = echarts.init(el.current!);
    instance.current = c;
    c.group = "sync";
    echarts.connect("sync");
    const resize = new ResizeObserver(() => c.resize());
    resize.observe(el.current!);
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape") toggle(false);
    };
    window.addEventListener("keydown", esc);
    return () => {
      resize.disconnect();
      c.dispose();
      window.removeEventListener("keydown", esc);
    };
  }, []);
  useEffect(() => {
    const c = instance.current!;
    const stop = end || Math.floor(Date.now() / 1000);
    const marks = events.filter(
      (e) =>
        ["takeover", "rebuild", "configuration_applied"].includes(e.kind) &&
        e.at <= stop &&
        e.at >= stop - windowSize,
    );
    const arr: any[] = [];
    const gap = Math.max(
      10,
      (windowSize / 480) * 2.5,
      windowSize > 604800 ? 610 : 0,
    );
    data.forEach((d, i) => {
      if (i && d.at - data[i - 1].at > gap) arr.push({ at: d.at - 1 });
      arr.push(d);
    });
    c.setOption(
      {
        animation: false,
        textStyle: { fontFamily: "system-ui" },
        grid: { left: 48, right: 19, top: 12, bottom: 30 },
        tooltip: {
          trigger: "axis",
          confine: true,
          backgroundColor: "#21252e",
          borderColor: "#393f50",
          textStyle: { color: "#eee", fontSize: 12 },
        },
        xAxis: {
          type: "time",
          min: (stop - windowSize) * 1000,
          max: stop * 1000,
          splitNumber: 5,
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: {
            color: "#8791a6",
            fontSize: 10,
            hideOverlap: true,
            formatter: (v) =>
              windowSize >= 604800
                ? new Date(v).toLocaleDateString("zh-CN", {
                    month: "numeric",
                    day: "numeric",
                  })
                : clock(v / 1000).slice(0, 5),
          },
        },
        yAxis: {
          type: "value",
          min: 0,
          splitNumber: 3,
          axisLabel: { color: "#8791a6", fontSize: 10 },
          splitLine: { lineStyle: { color: "#272c36", type: "dashed" } },
        },
        dataZoom: [
          {
            type: "inside",
            zoomOnMouseWheel: "ctrl",
            moveOnMouseMove: true,
            filterMode: "none",
          },
        ],
        series: keys.map((k) => ({
          id: k,
          name: tracks[k][0],
          type: "line",
          smooth: false,
          showSymbol: arr.length < 8,
          symbolSize: 4,
          lineStyle: { width: 1.7 },
          color: tracks[k][1],
          areaStyle: { opacity: 0.055 },
          data: arr.map((d) => [
            d.at * 1000,
            d[k] == null
              ? null
              : unit === "KB/s"
                ? +(d[k] / 1024).toFixed(1)
                : d[k],
          ]),
          markLine: {
            silent: true,
            symbol: "none",
            label: { show: false },
            lineStyle: { color: "#d29c4d", width: 1 },
            data: marks.map((e) => ({ xAxis: e.at * 1000 })),
          },
        })),
      },
      { replaceMerge: ["series"] },
    );
  }, [data, windowSize, end, keys.join(",")]);
  return (
    <section className={"chart " + (full ? "max" : "")}>
      <h2>
        {title} <small>{unit}</small>
        <div className="legends">
          {keys.map((k) => (
            <span key={k}>
              <em style={{ background: tracks[k][1] }} />
              {tracks[k][0]}
            </span>
          ))}
        </div>
        <button
          title="切换图表大小"
          className="icon"
          onClick={() => toggle(!full)}
        >
          {full ? <Minimize2 /> : <Maximize2 />}
        </button>
      </h2>
      <div ref={el} className="canvas" />
      {!data.length && <span className="noChart">等待采样</span>}
    </section>
  );
}
