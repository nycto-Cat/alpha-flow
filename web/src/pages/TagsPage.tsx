import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Button, Table, TBody, TD, TH, THead, TR } from "../components/ui";

type TagRow = {
  id: string;
  name: string;
  color?: string | null;
  description?: string | null;
  created_by?: string;
  created_at?: string | null;
  member_count?: number;
};

export function TagsPage() {
  const [items, setItems] = useState<TagRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [color, setColor] = useState("#5B8DEF");
  const [description, setDescription] = useState("");
  const [membersOf, setMembersOf] = useState<{
    tag: string;
    symbols: string[];
  } | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch("/api/tags");
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setItems(data.items || []);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const createTag = async () => {
    const n = name.trim();
    if (!n) return;
    setBusy(true);
    try {
      const res = await fetch("/api/tags", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: n,
          color,
          description: description.trim() || null,
          created_by: "user",
        }),
      });
      if (!res.ok) throw new Error(await res.text());
      setName("");
      setDescription("");
      await load();
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const renameTag = async (row: TagRow) => {
    const next = window.prompt("新标签名", row.name)?.trim();
    if (!next || next === row.name) return;
    setBusy(true);
    try {
      const res = await fetch(`/api/tags/${encodeURIComponent(row.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: next }),
      });
      if (!res.ok) throw new Error(await res.text());
      await load();
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const recolorTag = async (row: TagRow) => {
    const next = window.prompt("颜色 (#RRGGBB)", row.color || "#5B8DEF")?.trim();
    if (!next) return;
    setBusy(true);
    try {
      const res = await fetch(`/api/tags/${encodeURIComponent(row.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ color: next }),
      });
      if (!res.ok) throw new Error(await res.text());
      await load();
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const deleteTag = async (row: TagRow) => {
    if (!window.confirm(`删除标签「${row.name}」及其全部归属？`)) return;
    setBusy(true);
    try {
      const res = await fetch(`/api/tags/${encodeURIComponent(row.id)}`, {
        method: "DELETE",
      });
      if (!res.ok) throw new Error(await res.text());
      if (membersOf?.tag === row.name) setMembersOf(null);
      await load();
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const showMembers = async (row: TagRow) => {
    setBusy(true);
    try {
      const res = await fetch(`/api/tags/${encodeURIComponent(row.name)}/members`);
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setMembersOf({ tag: row.name, symbols: data.symbols || [] });
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="w-full space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">标签管理</h1>
          <p className="mt-1 text-[13px] text-muted">
            自定义标签 · 与行情筛选 / Agent assign_tag 共用
          </p>
        </div>
        <Link
          to="/stocks"
          className="text-[13px] text-accent hover:underline"
        >
          ← 行情中心
        </Link>
      </div>

      <div className="space-y-2 rounded-[8px] border border-line bg-panel p-4">
        <h2 className="text-[13px] font-semibold text-ink">新建标签</h2>
        <div className="flex flex-wrap gap-2">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="标签名"
            className="min-w-[140px] flex-1 rounded-[8px] border border-line bg-elevated px-3 py-1.5 text-[13px] text-ink"
          />
          <input
            type="color"
            value={color}
            onChange={(e) => setColor(e.target.value)}
            className="h-9 w-12 cursor-pointer rounded border border-line bg-elevated"
            title="颜色"
          />
          <input
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="说明（可选）"
            className="min-w-[160px] flex-[2] rounded-[8px] border border-line bg-elevated px-3 py-1.5 text-[13px] text-ink"
          />
          <Button size="sm" disabled={busy || !name.trim()} onClick={() => void createTag()}>
            创建
          </Button>
        </div>
      </div>

      {error ? <p className="text-[13px] text-up">{error}</p> : null}
      {loading ? <p className="text-[13px] text-muted">加载中…</p> : null}

      <div className="overflow-x-auto rounded-[8px] border border-line bg-panel">
        <Table>
          <THead>
            <TR>
              <TH>标签</TH>
              <TH>成员</TH>
              <TH>来源</TH>
              <TH>说明</TH>
              <TH>操作</TH>
            </TR>
          </THead>
          <TBody>
            {items.map((row) => (
              <TR key={row.id}>
                <TD>
                  <span
                    className="inline-flex items-center rounded-[4px] border px-1.5 py-0.5 text-[11px]"
                    style={
                      row.color
                        ? {
                            backgroundColor: `${row.color}33`,
                            borderColor: row.color,
                            color: "inherit",
                          }
                        : undefined
                    }
                  >
                    {row.name}
                  </span>
                </TD>
                <TD className="font-num">{row.member_count ?? 0}</TD>
                <TD className="text-[12px] text-muted">{row.created_by || "—"}</TD>
                <TD className="max-w-[220px] truncate text-[12px] text-muted">
                  {row.description || "—"}
                </TD>
                <TD>
                  <div className="flex flex-wrap gap-1">
                    <Button size="sm" variant="ghost" disabled={busy} onClick={() => void showMembers(row)}>
                      成员
                    </Button>
                    <Button size="sm" variant="ghost" disabled={busy} onClick={() => void renameTag(row)}>
                      改名
                    </Button>
                    <Button size="sm" variant="ghost" disabled={busy} onClick={() => void recolorTag(row)}>
                      颜色
                    </Button>
                    <Button size="sm" variant="ghost" disabled={busy} onClick={() => void deleteTag(row)}>
                      删除
                    </Button>
                  </div>
                </TD>
              </TR>
            ))}
            {!loading && items.length === 0 ? (
              <TR>
                <TD colSpan={5} className="py-8 text-center text-muted">
                  暂无标签，可在上方创建或由 Agent assign_tag 自动生成。
                </TD>
              </TR>
            ) : null}
          </TBody>
        </Table>
      </div>

      {membersOf ? (
        <div className="rounded-[8px] border border-line bg-panel p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-[13px] font-semibold text-ink">
              「{membersOf.tag}」成员（{membersOf.symbols.length}）
            </h2>
            <Button size="sm" variant="ghost" onClick={() => setMembersOf(null)}>
              关闭
            </Button>
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            {membersOf.symbols.length === 0 ? (
              <span className="text-[12px] text-muted">暂无成员</span>
            ) : (
              membersOf.symbols.map((s) => (
                <Link
                  key={s}
                  to={`/stock/${encodeURIComponent(s)}`}
                  className="rounded border border-line bg-elevated px-2 py-0.5 font-num text-[12px] text-accent hover:border-accent-dim"
                >
                  {s}
                </Link>
              ))
            )}
          </div>
        </div>
      ) : null}
    </div>
  );
}
