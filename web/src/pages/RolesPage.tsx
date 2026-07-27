import { useCallback, useEffect, useState } from "react";
import { Badge, Button, Card, CardHeader, Drawer } from "../components/ui";
import { ROLE_META } from "./chat/MessagePane";

type RoleItem = {
  id: string;
  name: string;
  builtin: boolean;
  description: string;
  model: string | null;
  allowed_tools: string[];
  can_delegate_to: string[];
  max_iterations: number;
  color: string;
  enabled: boolean;
  system_prompt: string;
};

type GrowthRow = {
  role_id: string;
  cards_total?: number;
  cards_hit?: number;
  cards_reviewed?: number;
  hit_rate?: number;
  group?: string;
  dimension?: string;
};

function isRoleGrowthRow(g: GrowthRow): boolean {
  if (!g.role_id) return false;
  if (g.group === "prediction" || g.group === "demo_isolated" || g.group === "flow_divergence") {
    return false;
  }
  if (g.dimension === "prediction" || g.dimension === "flow_divergence") return false;
  return true;
}

function formatHitRate(g: GrowthRow | undefined): string {
  if (!g) return "命中率 —";
  const reviewed = Number(g.cards_reviewed ?? 0);
  if (reviewed <= 0) return "命中率 暂无（0 张已判定）";
  const hit = Number(g.cards_hit ?? 0);
  const pct = (Number(g.hit_rate ?? 0) * 100).toFixed(1);
  return `命中率 ${pct}%（${hit}/${reviewed}）`;
}

export function RolesPage() {
  const [items, setItems] = useState<RoleItem[]>([]);
  const [growthByRole, setGrowthByRole] = useState<Map<string, GrowthRow>>(new Map());
  const [editing, setEditing] = useState<RoleItem | null>(null);
  const [draftPrompt, setDraftPrompt] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    const res = await fetch("/api/roles");
    if (!res.ok) throw new Error(await res.text());
    const data = (await res.json()) as { items: RoleItem[] };
    setItems(data.items);
  }, []);

  const loadGrowth = useCallback(async () => {
    try {
      const res = await fetch("/api/memory/growth");
      if (!res.ok) throw new Error(await res.text());
      const data = (await res.json()) as { items?: GrowthRow[] };
      const map = new Map<string, GrowthRow>();
      for (const row of data.items || []) {
        if (!isRoleGrowthRow(row)) continue;
        map.set(row.role_id, row);
      }
      setGrowthByRole(map);
    } catch (e) {
      console.warn("RolesPage: failed to load /api/memory/growth", e);
      setGrowthByRole(new Map());
    }
  }, []);

  useEffect(() => {
    void load().catch((e: Error) => setError(e.message));
    void loadGrowth();
  }, [load, loadGrowth]);

  const openEdit = (role: RoleItem) => {
    setEditing(role);
    setDraftPrompt(role.system_prompt || "");
  };

  const save = async () => {
    if (!editing) return;
    setSaving(true);
    try {
      const res = await fetch(`/api/roles/${editing.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ system_prompt: draftPrompt }),
      });
      if (!res.ok) throw new Error(await res.text());
      await load();
      setEditing(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const reloadYaml = async () => {
    await fetch("/api/roles/reload", { method: "POST" });
    await load();
  };

  const builtins = items.filter((r) => r.builtin);
  const customs = items.filter((r) => !r.builtin);

  return (
    <div className="w-full space-y-6">
      <div className="flex items-end justify-between gap-4">
        <div>
          <h1 className="text-page font-semibold text-ink">角色</h1>
          <p className="mt-1 text-muted">
            七个内置专家置顶；可编辑 system prompt（内存覆盖，热加载 YAML 可恢复）。
          </p>
        </div>
        <Button variant="secondary" onClick={() => void reloadYaml()}>
          热加载 YAML
        </Button>
      </div>

      {error ? <p className="text-[13px] text-up">{error}</p> : null}

      <section>
        <h2 className="mb-3 text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
          内置角色
        </h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {builtins.map((role) => (
            <RoleCard
              key={role.id}
              role={role}
              growth={growthByRole.get(role.id)}
              onEdit={() => openEdit(role)}
            />
          ))}
        </div>
      </section>

      {customs.length > 0 ? (
        <section>
          <h2 className="mb-3 text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
            自定义角色
          </h2>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {customs.map((role) => (
              <RoleCard
                key={role.id}
                role={role}
                growth={growthByRole.get(role.id)}
                onEdit={() => openEdit(role)}
              />
            ))}
          </div>
        </section>
      ) : (
        <p className="text-[12px] text-muted">
          自定义角色将在后续基于内置模板创建（YAML）。本期先完成内置七角色。
        </p>
      )}

      <Drawer
        open={Boolean(editing)}
        title={editing ? `编辑 · ${editing.name}` : "编辑"}
        onClose={() => setEditing(null)}
        width={520}
      >
        {editing ? (
          <div className="space-y-4">
            <p className="text-[13px] text-muted">{editing.description}</p>
            <label className="block text-[12px] text-muted">
              System prompt
              <textarea
                className="mt-1 min-h-[240px] w-full rounded-[8px] border border-line bg-elevated p-3 font-mono text-[12px] text-ink outline-none focus:border-accent-dim"
                value={draftPrompt}
                onChange={(e) => setDraftPrompt(e.target.value)}
              />
            </label>
            <div className="flex flex-wrap gap-2 text-[12px] text-muted">
              <Badge tone="muted">模型 {editing.model || "全局默认"}</Badge>
              <Badge tone="muted">迭代上限 {editing.max_iterations}</Badge>
            </div>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setEditing(null)}>
                取消
              </Button>
              <Button disabled={saving} onClick={() => void save()}>
                保存
              </Button>
            </div>
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}

function RoleCard({
  role,
  growth,
  onEdit,
}: {
  role: RoleItem;
  growth?: GrowthRow;
  onEdit: () => void;
}) {
  const rm = ROLE_META[role.id] || {
    label: role.name,
    bar: "bg-accent",
    avatar: role.name.slice(0, 1),
  };
  return (
    <Card className="flex flex-col p-0">
      <CardHeader
        title={role.name}
        action={role.builtin ? <Badge tone="accent">内置</Badge> : <Badge>自定义</Badge>}
      />
      <div className="flex flex-1 flex-col gap-3 p-4">
        <div className="flex items-center gap-3">
          <div
            className={`flex h-9 w-9 items-center justify-center rounded-[8px] text-[13px] font-semibold text-base ${rm.bar}`}
          >
            {rm.avatar}
          </div>
          <p className="text-[13px] text-muted">{role.description}</p>
        </div>
        <div className="flex flex-wrap gap-1">
          {role.allowed_tools.slice(0, 4).map((t) => (
            <Badge key={t} tone="muted">
              {t}
            </Badge>
          ))}
          {role.allowed_tools.length === 0 ? <Badge tone="warn">无工具</Badge> : null}
        </div>
        <div className="mt-auto flex items-center justify-between">
          <span className="font-num text-[12px] text-muted">{formatHitRate(growth)}</span>
          <Button size="sm" variant="secondary" onClick={onEdit}>
            编辑
          </Button>
        </div>
      </div>
    </Card>
  );
}
