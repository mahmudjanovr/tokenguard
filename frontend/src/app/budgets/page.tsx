"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Plus, Trash2, Wallet } from "lucide-react";
import { DashboardShell } from "@/components/layout/DashboardShell";
import {
  Alert,
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  EmptyState,
  Input,
  Label,
  Modal,
  Select,
  Skeleton,
} from "@/components/ui/primitives";
import { ApiError, budgetsApi, gatewayKeysApi } from "@/lib/api";
import { formatCurrency, formatPercent } from "@/lib/format";
import type { BudgetPeriod, BudgetResponse, GatewayKeyResponse } from "@/types/api";

export default function BudgetsPage() {
  const [budgets, setBudgets] = useState<BudgetResponse[]>([]);
  const [keys, setKeys] = useState<GatewayKeyResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState("");
  const [gatewayKeyId, setGatewayKeyId] = useState("");
  const [period, setPeriod] = useState<BudgetPeriod>("monthly");
  const [limitAmount, setLimitAmount] = useState("25.00");
  const [softAlertRatio, setSoftAlertRatio] = useState("0.80");
  const [hardStop, setHardStop] = useState(true);
  const [saving, setSaving] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [b, k] = await Promise.all([budgetsApi.list(), gatewayKeysApi.list()]);
      setBudgets(b);
      setKeys(k);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load budgets.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const keyNameById = new Map(keys.map((k) => [k.id, k.name]));

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      await budgetsApi.create({
        name: name.trim(),
        gateway_key_id: gatewayKeyId || null,
        period,
        limit_amount: limitAmount.trim(),
        soft_alert_ratio: softAlertRatio.trim(),
        hard_stop: hardStop,
      });
      setCreateOpen(false);
      setName("");
      setGatewayKeyId("");
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to create budget.");
    } finally {
      setSaving(false);
    }
  };

  const handleToggleActive = async (budget: BudgetResponse) => {
    setBusyId(budget.id);
    setError(null);
    try {
      await budgetsApi.update(budget.id, { is_active: !budget.is_active });
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to update budget.");
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (id: string) => {
    setBusyId(id);
    setError(null);
    try {
      await budgetsApi.delete(id);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to delete budget.");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <DashboardShell
      title="Budgets"
      description="UTC daily, weekly, and monthly spending caps with soft alerts and hard-stop enforcement"
      actions={
        <Button size="sm" onClick={() => setCreateOpen(true)}>
          <Plus className="h-3.5 w-3.5" />
          New budget
        </Button>
      }
    >
      <div className="space-y-6">
        {error && <Alert variant="error">{error}</Alert>}

        {loading ? (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <Skeleton className="h-44 w-full" />
            <Skeleton className="h-44 w-full" />
          </div>
        ) : budgets.length === 0 ? (
          <EmptyState
            icon={<Wallet className="h-5 w-5" />}
            title="No spending budgets configured"
            description="Create a daily, weekly, or monthly budget to receive warnings or automatically block requests with HTTP 402."
            action={
              <Button size="sm" onClick={() => setCreateOpen(true)}>
                <Plus className="h-3.5 w-3.5" /> New budget
              </Button>
            }
          />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {budgets.map((b) => {
              const pct = Math.min(100, Math.max(0, Number(b.utilization_ratio) * 100));
              const barColor =
                b.status === "exceeded"
                  ? "bg-rose-500"
                  : b.status === "warning"
                    ? "bg-amber-400"
                    : "bg-emerald-500";
              return (
                <Card key={b.id}>
                  <CardHeader>
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <CardTitle className="truncate">{b.name}</CardTitle>
                        <Badge variant={b.is_active ? "info" : "default"}>{b.period}</Badge>
                        {b.hard_stop && <Badge variant="danger">hard-stop</Badge>}
                      </div>
                      <CardDescription className="mt-0.5">
                        {b.gateway_key_id
                          ? `Key: ${keyNameById.get(b.gateway_key_id) ?? b.gateway_key_id.slice(0, 8)}`
                          : "Account-wide budget"}
                      </CardDescription>
                    </div>
                    <Badge
                      variant={
                        b.status === "exceeded"
                          ? "danger"
                          : b.status === "warning"
                            ? "warning"
                            : "success"
                      }
                    >
                      {b.status}
                    </Badge>
                  </CardHeader>
                  <CardContent className="space-y-4">
                    <div className="space-y-1.5">
                      <div className="flex items-baseline justify-between font-mono text-xs">
                        <span className="text-zinc-100">
                          {formatCurrency(b.current_spend)}{" "}
                          <span className="text-zinc-500">/ {formatCurrency(b.limit_amount)}</span>
                        </span>
                        <span className="text-zinc-400">{formatPercent(b.utilization_ratio)}</span>
                      </div>
                      <div className="h-2 w-full overflow-hidden rounded-full bg-zinc-800">
                        <div className={`h-full ${barColor}`} style={{ width: `${pct}%` }} />
                      </div>
                      <div className="flex justify-between text-[11px] text-zinc-500">
                        <span>Remaining: {formatCurrency(b.remaining_amount)}</span>
                        <span>Soft alert at {formatPercent(b.soft_alert_ratio)}</span>
                      </div>
                    </div>

                    <div className="flex justify-end gap-2 border-t border-zinc-800/70 pt-3">
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={busyId === b.id}
                        onClick={() => handleToggleActive(b)}
                      >
                        {b.is_active ? "Pause" : "Activate"}
                      </Button>
                      <Button
                        variant="danger"
                        size="sm"
                        disabled={busyId === b.id}
                        onClick={() => handleDelete(b.id)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        Delete
                      </Button>
                    </div>
                  </CardContent>
                </Card>
              );
            })}
          </div>
        )}
      </div>

      <Modal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title="Create Spending Budget"
        description="Limits are evaluated against complete UTC UsageLog spend."
      >
        <form onSubmit={handleCreate} className="space-y-4">
          <div>
            <Label htmlFor="b-name">Budget Name</Label>
            <Input
              id="b-name"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Monthly AI Cap"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <Label htmlFor="b-period">Period (UTC)</Label>
              <Select
                id="b-period"
                value={period}
                onChange={(e) => setPeriod(e.target.value as BudgetPeriod)}
              >
                <option value="daily">Daily</option>
                <option value="weekly">Weekly (ISO Mon)</option>
                <option value="monthly">Monthly</option>
              </Select>
            </div>
            <div>
              <Label htmlFor="b-scope">Scope</Label>
              <Select
                id="b-scope"
                value={gatewayKeyId}
                onChange={(e) => setGatewayKeyId(e.target.value)}
              >
                <option value="">Account-wide</option>
                {keys.map((k) => (
                  <option key={k.id} value={k.id}>
                    Key: {k.name}
                  </option>
                ))}
              </Select>
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <Label htmlFor="b-limit">Limit Amount (USD)</Label>
              <Input
                id="b-limit"
                type="number"
                step="0.01"
                min="0.01"
                required
                value={limitAmount}
                onChange={(e) => setLimitAmount(e.target.value)}
              />
            </div>
            <div>
              <Label htmlFor="b-ratio">Soft Alert Ratio (0–1)</Label>
              <Input
                id="b-ratio"
                type="number"
                step="0.05"
                min="0.05"
                max="1"
                required
                value={softAlertRatio}
                onChange={(e) => setSoftAlertRatio(e.target.value)}
              />
            </div>
          </div>
          <label className="flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
            <input
              type="checkbox"
              checked={hardStop}
              onChange={(e) => setHardStop(e.target.checked)}
              className="rounded border-zinc-700 bg-zinc-900 accent-emerald-500"
            />
            Enforce hard stop (block gateway requests with HTTP 402 once limit is reached)
          </label>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={saving}>
              Create Budget
            </Button>
          </div>
        </form>
      </Modal>
    </DashboardShell>
  );
}
