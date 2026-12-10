"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  Activity,
  ArrowRight,
  Coins,
  Cpu,
  RefreshCw,
  TriangleAlert,
  Wallet,
} from "lucide-react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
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
  Skeleton,
} from "@/components/ui/primitives";
import { ApiError, budgetsApi, usageApi } from "@/lib/api";
import {
  formatCompactNumber,
  formatCurrency,
  formatNumber,
  formatPercent,
  providerLabel,
} from "@/lib/format";
import type {
  BudgetResponse,
  UsageByModelItem,
  UsageByProviderItem,
  UsageSummaryResponse,
  UsageTimelinePoint,
} from "@/types/api";

type RangeOption = "7d" | "30d" | "90d" | "all";

function getStartDateForRange(range: RangeOption): string | undefined {
  if (range === "all") return undefined;
  const days = range === "7d" ? 7 : range === "30d" ? 30 : 90;
  const d = new Date(Date.now() - days * 24 * 60 * 60 * 1000);
  return d.toISOString();
}

export default function OverviewPage() {
  const [range, setRange] = useState<RangeOption>("30d");
  const [chartMetric, setChartMetric] = useState<"tokens" | "cost">("tokens");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [summary, setSummary] = useState<UsageSummaryResponse | null>(null);
  const [timeline, setTimeline] = useState<UsageTimelinePoint[]>([]);
  const [byProvider, setByProvider] = useState<UsageByProviderItem[]>([]);
  const [byModel, setByModel] = useState<UsageByModelItem[]>([]);
  const [budgets, setBudgets] = useState<BudgetResponse[]>([]);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    const start_date = getStartDateForRange(range);
    try {
      const [sum, tl, prov, mod, bud] = await Promise.all([
        usageApi.summary({ start_date }),
        usageApi.timeline({ start_date }),
        usageApi.byProvider({ start_date }),
        usageApi.byModel({ start_date }),
        budgetsApi.list(),
      ]);
      setSummary(sum);
      setTimeline(tl);
      setByProvider(prov);
      setByModel(mod);
      setBudgets(bud);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load analytics overview.");
    } finally {
      setLoading(false);
    }
  }, [range]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // Aggregate timeline by UTC date for chart display
  const timelineChartData = useMemo(() => {
    const grouped = new Map<string, { date: string; tokens: number; cost: number; requests: number }>();
    for (const pt of timeline) {
      const existing = grouped.get(pt.date) ?? { date: pt.date, tokens: 0, cost: 0, requests: 0 };
      existing.tokens += pt.known_total_tokens;
      existing.cost += Number(pt.known_cost_total || 0);
      existing.requests += pt.total_requests;
      grouped.set(pt.date, existing);
    }
    return Array.from(grouped.values()).sort((a, b) => a.date.localeCompare(b.date));
  }, [timeline]);

  const providerChartData = useMemo(() => {
    const grouped = new Map<string, { provider: string; tokens: number; cost: number; requests: number }>();
    for (const item of byProvider) {
      const key = item.provider;
      const existing = grouped.get(key) ?? {
        provider: providerLabel(key),
        tokens: 0,
        cost: 0,
        requests: 0,
      };
      existing.tokens += item.known_total_tokens;
      existing.cost += Number(item.known_cost_total || 0);
      existing.requests += item.total_requests;
      grouped.set(key, existing);
    }
    return Array.from(grouped.values());
  }, [byProvider]);

  const activeBudgets = useMemo(() => budgets.filter((b) => b.is_active), [budgets]);
  const alertBudgets = useMemo(
    () => activeBudgets.filter((b) => b.status === "warning" || b.status === "exceeded"),
    [activeBudgets],
  );

  return (
    <DashboardShell
      title="Overview"
      description="Real-time AI token consumption, multi-currency spend, and budget health"
      actions={
        <div className="flex items-center gap-2">
          <div className="flex rounded-lg border border-zinc-800 bg-zinc-950 p-0.5 text-xs">
            {(["7d", "30d", "90d", "all"] as RangeOption[]).map((opt) => (
              <button
                key={opt}
                type="button"
                onClick={() => setRange(opt)}
                className={`rounded-md px-2.5 py-1 font-mono uppercase transition-colors cursor-pointer ${
                  range === opt
                    ? "bg-zinc-800 text-zinc-100"
                    : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                {opt}
              </button>
            ))}
          </div>
          <Button variant="secondary" size="sm" onClick={loadData} loading={loading}>
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </Button>
        </div>
      }
    >
      <div className="space-y-6">
        {error && (
          <Alert variant="error" title="Could not load overview metrics">
            {error}
          </Alert>
        )}

        {summary?.has_incomplete_costs && (
          <Alert variant="warning" title="Incomplete cost records detected">
            {formatNumber(summary.incomplete_cost_requests)} request(s) in this window are missing
            pricing or token usage and are excluded from known cost totals.
          </Alert>
        )}

        {/* KPI Cards */}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between text-xs text-zinc-400">
                <span>Known Spend</span>
                <Coins className="h-4 w-4 text-emerald-400" />
              </div>
              {loading ? (
                <Skeleton className="mt-3 h-7 w-28" />
              ) : summary && summary.costs_by_currency.length > 1 ? (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {summary.costs_by_currency.map((c) => (
                    <Badge key={c.currency} variant="success" className="font-mono text-xs">
                      {formatCurrency(c.known_cost_total, c.currency)}
                    </Badge>
                  ))}
                </div>
              ) : (
                <div className="mt-2 font-mono text-2xl font-semibold text-zinc-100">
                  {formatCurrency(summary?.known_cost_total ?? "0", summary?.currency ?? "USD")}
                </div>
              )}
              <div className="mt-1.5 text-[11px] text-zinc-500">
                {summary
                  ? `${formatNumber(summary.complete_cost_requests)} priced requests`
                  : "Decimal-exact ledger"}
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between text-xs text-zinc-400">
                <span>Total Tokens</span>
                <Cpu className="h-4 w-4 text-sky-400" />
              </div>
              {loading ? (
                <Skeleton className="mt-3 h-7 w-28" />
              ) : (
                <div className="mt-2 font-mono text-2xl font-semibold text-zinc-100">
                  {formatCompactNumber(summary?.known_total_tokens ?? 0)}
                </div>
              )}
              <div className="mt-1.5 font-mono text-[11px] text-zinc-500">
                {summary
                  ? `In ${formatCompactNumber(summary.known_input_tokens)} · Out ${formatCompactNumber(summary.known_output_tokens)} · Cache ${formatCompactNumber(summary.known_cached_input_tokens)}`
                  : "Input / Output / Cached"}
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between text-xs text-zinc-400">
                <span>Gateway Requests</span>
                <Activity className="h-4 w-4 text-violet-400" />
              </div>
              {loading ? (
                <Skeleton className="mt-3 h-7 w-24" />
              ) : (
                <div className="mt-2 font-mono text-2xl font-semibold text-zinc-100">
                  {formatNumber(summary?.total_requests ?? 0)}
                </div>
              )}
              <div className="mt-1.5 text-[11px] text-zinc-500">
                {summary && summary.missing_usage_requests > 0
                  ? `${formatNumber(summary.missing_usage_requests)} missing token usage`
                  : "All reported by provider"}
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between text-xs text-zinc-400">
                <span>Active Budgets</span>
                <Wallet className="h-4 w-4 text-amber-400" />
              </div>
              {loading ? (
                <Skeleton className="mt-3 h-7 w-20" />
              ) : (
                <div className="mt-2 flex items-baseline gap-2">
                  <span className="font-mono text-2xl font-semibold text-zinc-100">
                    {activeBudgets.length}
                  </span>
                  {alertBudgets.length > 0 && (
                    <Badge variant="warning">
                      <TriangleAlert className="mr-1 h-3 w-3" />
                      {alertBudgets.length} alert
                    </Badge>
                  )}
                </div>
              )}
              <div className="mt-1.5 text-[11px] text-zinc-500">
                {budgets.length} total configured
              </div>
            </CardContent>
          </Card>
        </div>

        {/* Charts */}
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
          <Card className="lg:col-span-2">
            <CardHeader>
              <div>
                <CardTitle>Daily UTC Activity</CardTitle>
                <CardDescription>Aggregated token volume and known spend by UTC day</CardDescription>
              </div>
              <div className="flex rounded-lg border border-zinc-800 bg-zinc-950 p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => setChartMetric("tokens")}
                  className={`rounded-md px-2.5 py-1 cursor-pointer ${
                    chartMetric === "tokens"
                      ? "bg-zinc-800 text-zinc-100"
                      : "text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  Tokens
                </button>
                <button
                  type="button"
                  onClick={() => setChartMetric("cost")}
                  className={`rounded-md px-2.5 py-1 cursor-pointer ${
                    chartMetric === "cost"
                      ? "bg-zinc-800 text-zinc-100"
                      : "text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  Spend
                </button>
              </div>
            </CardHeader>
            <CardContent>
              {loading ? (
                <Skeleton className="h-64 w-full" />
              ) : timelineChartData.length === 0 ? (
                <EmptyState
                  icon={<Activity className="h-5 w-5" />}
                  title="No usage data yet"
                  description="Send requests through POST /api/v1/gateway/chat/completions to populate your daily UTC timeline."
                />
              ) : (
                <div className="h-64 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <AreaChart data={timelineChartData}>
                      <defs>
                        <linearGradient id="tgAreaGrad" x1="0" y1="0" x2="0" y2="1">
                          <stop offset="5%" stopColor="#10b981" stopOpacity={0.35} />
                          <stop offset="95%" stopColor="#10b981" stopOpacity={0} />
                        </linearGradient>
                      </defs>
                      <CartesianGrid strokeDasharray="3 3" stroke="#27272a" vertical={false} />
                      <XAxis dataKey="date" stroke="#71717a" fontSize={11} tickLine={false} />
                      <YAxis
                        stroke="#71717a"
                        fontSize={11}
                        tickLine={false}
                        tickFormatter={(v: number) =>
                          chartMetric === "cost" ? `$${v.toFixed(2)}` : formatCompactNumber(v)
                        }
                      />
                      <Tooltip
                        contentStyle={{
                          backgroundColor: "#18181b",
                          border: "1px solid #27272a",
                          borderRadius: "8px",
                          fontSize: "12px",
                        }}
                      />
                      <Area
                        type="monotone"
                        dataKey={chartMetric}
                        stroke="#10b981"
                        strokeWidth={2}
                        fill="url(#tgAreaGrad)"
                      />
                    </AreaChart>
                  </ResponsiveContainer>
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <div>
                <CardTitle>Provider Breakdown</CardTitle>
                <CardDescription>Token consumption across AI providers</CardDescription>
              </div>
            </CardHeader>
            <CardContent>
              {loading ? (
                <Skeleton className="h-64 w-full" />
              ) : providerChartData.length === 0 ? (
                <EmptyState
                  icon={<Cpu className="h-5 w-5" />}
                  title="No provider traffic"
                  description="Configure an encrypted provider key and send a gateway request."
                  action={
                    <Link href="/providers">
                      <Button variant="secondary" size="sm">
                        Configure providers
                      </Button>
                    </Link>
                  }
                />
              ) : (
                <div className="h-64 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={providerChartData} layout="vertical">
                      <CartesianGrid strokeDasharray="3 3" stroke="#27272a" horizontal={false} />
                      <XAxis
                        type="number"
                        stroke="#71717a"
                        fontSize={11}
                        tickFormatter={(v: number) => formatCompactNumber(v)}
                      />
                      <YAxis
                        type="category"
                        dataKey="provider"
                        stroke="#a1a1aa"
                        fontSize={11}
                        width={90}
                      />
                      <Tooltip
                        contentStyle={{
                          backgroundColor: "#18181b",
                          border: "1px solid #27272a",
                          borderRadius: "8px",
                          fontSize: "12px",
                        }}
                      />
                      <Bar dataKey="tokens" fill="#38bdf8" radius={[0, 4, 4, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Bottom Row: Top Models + Live Budgets */}
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
          <Card className="lg:col-span-2">
            <CardHeader>
              <div>
                <CardTitle>Usage by Model</CardTitle>
                <CardDescription>Requests, token totals, and known spend per model</CardDescription>
              </div>
              <Link href="/usage">
                <Button variant="ghost" size="sm">
                  View logs <ArrowRight className="h-3.5 w-3.5" />
                </Button>
              </Link>
            </CardHeader>
            <CardContent className="p-0">
              {loading ? (
                <div className="space-y-2 p-5">
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-8 w-full" />
                </div>
              ) : byModel.length === 0 ? (
                <div className="p-5">
                  <EmptyState
                    icon={<Activity className="h-5 w-5" />}
                    title="No model usage recorded"
                    description="Model-level cost and token breakdowns appear here automatically."
                  />
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-zinc-800/80 text-[11px] uppercase tracking-wider text-zinc-500">
                      <tr>
                        <th className="px-5 py-3 font-medium">Provider</th>
                        <th className="px-5 py-3 font-medium">Model</th>
                        <th className="px-5 py-3 font-medium text-right">Requests</th>
                        <th className="px-5 py-3 font-medium text-right">Tokens</th>
                        <th className="px-5 py-3 font-medium text-right">Known Cost</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-zinc-800/60">
                      {byModel.map((row) => (
                        <tr
                          key={`${row.provider}-${row.model_name}-${row.currency ?? "none"}`}
                          className="hover:bg-zinc-900/50"
                        >
                          <td className="px-5 py-3 text-zinc-300">{providerLabel(row.provider)}</td>
                          <td className="px-5 py-3 font-mono text-zinc-100">{row.model_name}</td>
                          <td className="px-5 py-3 font-mono text-right text-zinc-300">
                            {formatNumber(row.total_requests)}
                          </td>
                          <td className="px-5 py-3 font-mono text-right text-zinc-300">
                            {formatNumber(row.known_total_tokens)}
                          </td>
                          <td className="px-5 py-3 font-mono text-right text-emerald-300">
                            {formatCurrency(row.known_cost_total, row.currency ?? "USD")}
                            {row.has_incomplete_costs && (
                              <Badge variant="warning" className="ml-2">
                                partial
                              </Badge>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <div>
                <CardTitle>Budget Health</CardTitle>
                <CardDescription>Live UTC period utilization</CardDescription>
              </div>
              <Link href="/budgets">
                <Button variant="ghost" size="sm">
                  Manage <ArrowRight className="h-3.5 w-3.5" />
                </Button>
              </Link>
            </CardHeader>
            <CardContent>
              {loading ? (
                <div className="space-y-3">
                  <Skeleton className="h-14 w-full" />
                  <Skeleton className="h-14 w-full" />
                </div>
              ) : activeBudgets.length === 0 ? (
                <EmptyState
                  icon={<Wallet className="h-5 w-5" />}
                  title="No active budgets"
                  description="Set daily, weekly, or monthly spending limits with optional hard stops."
                  action={
                    <Link href="/budgets">
                      <Button variant="secondary" size="sm">
                        Create budget
                      </Button>
                    </Link>
                  }
                />
              ) : (
                <div className="space-y-4">
                  {activeBudgets.slice(0, 5).map((b) => {
                    const pct = Math.min(100, Math.max(0, Number(b.utilization_ratio) * 100));
                    const barColor =
                      b.status === "exceeded"
                        ? "bg-rose-500"
                        : b.status === "warning"
                          ? "bg-amber-400"
                          : "bg-emerald-500";
                    return (
                      <div key={b.id} className="space-y-1.5">
                        <div className="flex items-center justify-between text-xs">
                          <span className="font-medium text-zinc-200 truncate">{b.name}</span>
                          <Badge
                            variant={
                              b.status === "exceeded"
                                ? "danger"
                                : b.status === "warning"
                                  ? "warning"
                                  : "success"
                            }
                          >
                            {formatPercent(b.utilization_ratio)}
                          </Badge>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-zinc-800">
                          <div className={`h-full ${barColor}`} style={{ width: `${pct}%` }} />
                        </div>
                        <div className="flex justify-between font-mono text-[11px] text-zinc-500">
                          <span>{formatCurrency(b.current_spend)} spent</span>
                          <span>
                            {formatCurrency(b.limit_amount)} / {b.period}
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </DashboardShell>
  );
}
