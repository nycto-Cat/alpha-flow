/**
 * Log viewer — /logs
 * Tail whitelist files under data/logs with level filter + follow mode.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Badge, Button, Card, CardHeader } from "../components/ui";

type LogFile = {
  name: string;
  exists: boolean;
  size: number;
  mtime: number | null;
  archived?: boolean;
  kind?: string;
};

type LevelFilter = "ALL" | "INFO" | "WARN" | "ERROR";

const LEVELS: LevelFilter[] = ["ALL", "INFO", "WARN", "ERROR"];

function lineLevel(line: string): LevelFilter | "OTHER" {
  if (/\bERROR\b|Exception|Traceback|failed/i.test(line)) return "ERROR";
  if (/\bWARN(ING)?\b/i.test(line)) return "WARN";
  if (/\bINFO\b/i.test(line)) return "INFO";
  return "OTHER";
}

function lineClass(line: string): string {
  const lv = lineLevel(line);
  if (lv === "ERROR") return "text-up";
  if (lv === "WARN") return "text-warn";
  if (lv === "INFO") return "text-muted";
  return "text-ink/80";
}

export function LogsPage() {
  const [params, setParams] = useSearchParams();
  const initialFile = params.get("file") || "scheduler.log";
  const [files, setFiles] = useState<LogFile[]>([]);
  const [file, setFile] = useState(initialFile);
  const [lines, setLines] = useState<string[]>([]);
  const [level, setLevel] = useState<LevelFilter>("ALL");
  const [follow, setFollow] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [size, setSize] = useState(0);
  const offsetRef = useRef(0);
  const boxRef = useRef<HTMLPreElement | null>(null);
  const stickBottom = useRef(true);

  const loadFiles = useCallback(async () => {
    const res = await fetch("/api/logs/files");
    if (!res.ok) return;
    const data = await res.json();
    setFiles(data.items || []);
  }, []);

  const loadTail = useCallback(
    async (opts?: { reset?: boolean }) => {
      setLoading(true);
      setError(null);
      try {
        if (opts?.reset) {
          const res = await fetch(
            `/api/logs/tail?file=${encodeURIComponent(file)}&lines=500&from_end=true`,
          );
          if (!res.ok) throw new Error(await res.text());
          const data = await res.json();
          setLines(data.lines || []);
          setSize(data.size || 0);
          offsetRef.current = data.next_offset || data.size || 0;
        } else {
          const res = await fetch(
            `/api/logs/tail?file=${encodeURIComponent(file)}&lines=2000&from_end=false&offset=${offsetRef.current}`,
          );
          if (!res.ok) throw new Error(await res.text());
          const data = await res.json();
          const more: string[] = data.lines || [];
          if (more.length) {
            setLines((prev) => [...prev, ...more].slice(-5000));
          }
          setSize(data.size || 0);
          offsetRef.current = data.next_offset ?? offsetRef.current;
        }
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setLoading(false);
      }
    },
    [file],
  );

  useEffect(() => {
    void loadFiles();
  }, [loadFiles]);

  useEffect(() => {
    setParams((p) => {
      const next = new URLSearchParams(p);
      next.set("file", file);
      return next;
    });
    offsetRef.current = 0;
    void loadTail({ reset: true });
  }, [file, loadTail, setParams]);

  useEffect(() => {
    if (!follow) return;
    const t = window.setInterval(() => {
      void loadTail({ reset: false });
    }, 3000);
    return () => window.clearInterval(t);
  }, [follow, loadTail]);

  useEffect(() => {
    if (stickBottom.current && boxRef.current) {
      boxRef.current.scrollTop = boxRef.current.scrollHeight;
    }
  }, [lines]);

  const tailableFiles = useMemo(
    () => files.filter((f) => f.kind !== "zip" && !f.name.startsWith("archive/")),
    [files],
  );

  const filtered = useMemo(() => {
    if (level === "ALL") return lines;
    return lines.filter((ln) => {
      const lv = lineLevel(ln);
      if (level === "ERROR") return lv === "ERROR";
      if (level === "WARN") return lv === "WARN" || lv === "ERROR";
      if (level === "INFO") return lv === "INFO" || lv === "WARN" || lv === "ERROR";
      return true;
    });
  }, [lines, level]);

  return (
    <div className="flex w-full flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">日志</h1>
          <p className="mt-1 text-[13px] text-muted">
            data/logs 白名单文件 · 类 tail -f 跟随
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="muted">{(size / 1024).toFixed(1)} KB</Badge>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => setFollow((v) => !v)}
          >
            {follow ? "暂停跟随" : "开始跟随"}
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={loading}
            onClick={() => void loadTail({ reset: true })}
          >
            {loading ? "加载中…" : "重新加载"}
          </Button>
          <a
            className="inline-flex items-center rounded-[8px] border border-line px-2.5 py-1 text-[12px] text-accent hover:border-accent-dim"
            href={`/api/logs/download?file=${encodeURIComponent(file)}`}
          >
            下载
          </a>
        </div>
      </div>

      <div className="flex flex-wrap gap-1.5">
        {tailableFiles.map((f) => (
          <button
            key={f.name}
            type="button"
            onClick={() => setFile(f.name)}
            className={[
              "rounded-[6px] border px-2.5 py-1 text-[12px] transition-colors",
              file === f.name
                ? "border-accent bg-elevated text-accent"
                : "border-line text-muted hover:text-ink",
            ].join(" ")}
          >
            {f.name}
            {f.archived ? " · 归档" : ""}
            {!f.exists ? " · 空" : ""}
          </button>
        ))}
        {files
          .filter((f) => f.kind === "zip")
          .map((f) => (
            <a
              key={f.name}
              className="rounded-[6px] border border-line px-2.5 py-1 text-[12px] text-accent hover:border-accent-dim"
              href={`/api/logs/download?file=${encodeURIComponent(f.name)}`}
            >
              {f.name}
            </a>
          ))}
      </div>

      <div className="flex flex-wrap gap-1.5">
        {LEVELS.map((lv) => (
          <button
            key={lv}
            type="button"
            onClick={() => setLevel(lv)}
            className={[
              "rounded-[6px] border px-2 py-0.5 text-[11px]",
              level === lv
                ? "border-accent text-accent"
                : "border-line text-muted hover:text-ink",
            ].join(" ")}
          >
            {lv}
          </button>
        ))}
        {follow ? <Badge tone="fresh">跟随中 · 3s</Badge> : <Badge tone="warn">已暂停</Badge>}
      </div>

      {error ? (
        <p className="rounded-[8px] border border-up/30 bg-up/10 px-3 py-2 text-[13px] text-up">
          {error}
        </p>
      ) : null}

      <Card className="hover:border-line">
        <CardHeader title={file} subtitle={`${filtered.length} 行显示`} />
        <pre
          ref={boxRef}
          className="max-h-[65vh] overflow-auto bg-base px-3 py-2 font-num text-[11px] leading-relaxed"
          onScroll={(e) => {
            const el = e.currentTarget;
            stickBottom.current =
              el.scrollHeight - el.scrollTop - el.clientHeight < 48;
          }}
        >
          {filtered.length === 0 ? (
            <span className="text-muted">（无日志行）</span>
          ) : (
            filtered.map((ln, i) => (
              <div key={`${i}-${ln.slice(0, 24)}`} className={lineClass(ln)}>
                {ln}
              </div>
            ))
          )}
        </pre>
      </Card>
    </div>
  );
}
