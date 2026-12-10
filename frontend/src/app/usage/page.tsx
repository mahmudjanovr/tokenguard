"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Activity, ChevronLeft, ChevronRight, Eye, Filter, RefreshCw } from "lucide-react";
import { DashboardShell } from "@/components/layout/DashboardShell";
import {
  Alert,
  Badge,
  Button,
  Card,
  CardContent,
  EmptyState,
  Input,
  Label,
  Modal,
  Select,
  Skeleton,
} from "@/components/ui/primitives";
import { ApiError, usageApi } from "@/lib/api";
import {
  formatCurrency,
  formatDateTime,
  formatLatency,
  formatNumber,
  providerLabel,
} from "@/lib/format";
import type { UsageLogResponse } from "@/types/api";

const PAGE_SIZE = 25;

export default function UsageLogsPage() {
  const [provider, setProvider] = useState("");
  const [modelName, setModelName] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [offset, setOffset] = useState(0);

  const [items, setItems] = useState<UsageLogResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<UsageLogResponse | null>(null);

  const fetchLogs = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await usageApi.list({
        provider: provider || undefined,
        model_name: modelName.trim() || undefined,
        start_date: startDate ? new Date(`${startDate}T00:00:00Z`).toISOString() : undefined,
        end_date: endDate ? new Date(`${endDate}T23:59:59Z`).toISOString() : undefined,
        limit: PAGE_SIZE,
        offset,
      });
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load usage logs.");
    } finally {
      setLoading(false);
    }
  }, [provider, modelName, startDate, endDate, offset]);

  useEffect(() => {
    void fetchLogs();
  }, [fetchLogs]);

  const handleFilterSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setOffset(0);
    void fetchLogs();
  };

  const handleReset = () => {
    setProvider("");
    setModelName("");
    setStartDate("");
    setEndDate("");
    setOffset(0);
  };

  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(offset + PAGE_SIZE, total);

  return (
    <DashboardShell
      title="Usage Logs"
      description="Immutable token consumption ledger, cost calculations, and pricing snapshots"
      actions={
        <Button variant="secondary" size="sm" onClick={fetchLogs} loading={loading}>
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </Button>
      }
    >
      <div className="space-y-5">
        <Card>
          <CardContent className="p-4">
            <form
              onSubmit={handleFilterSubmit}
              className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5"
            >
              <div>
                <Label htmlFor="filter-provider">Provider</Label>
                <Select
                  id="filter-provider"
                  value={provider}
                  onChange={(e) => {
                    setProvider(e.target.value);
                    setOffset(0);
                  }}
                >
                  <option value="">All providers</option>
                  <option value="openai">OpenAI</option>
                  <option value="gemini">Google Gemini</option>
                  <option value="anthropic">Anthropic</option>
                  <option value="openrouter">OpenRouter</option>
                </Select>
              </div>
              <div>
                <Label htmlFor="filter-model">Model</Label>
                <Input
                  id="filter-model"
                  value={modelName}
                  onChange={(e) => setModelName(e.target.value)}
                  placeholder="Exact model ID (e.g. gpt-4o)"
                />
              </div>
              <div>
                <Label htmlFor="filter-start">Start Date (UTC)</Label>
                <Input
                  id="filter-start"
                  type="date"
                  value={startDate}
                  onChange={(e) => {
                    setStartDate(e.target.value);
                    setOffset(0);
                  }}
                />
              </div>
              <div>
                <Label htmlFor="filter-end">End Date (UTC)</Label>
                <Input
                  id="filter-end"
                  type="date"
                  value={endDate}
                  onChange={(e) => {
                    setEndDate(e.target.value);
                    setOffset(0);
                  }}
                />
              </div>
              <div className="flex items-end gap-2">
                <Button type="submit" size="md" className="flex-1">
                  <Filter className="h-3.5 w-3.5" />
                  Apply
                </Button>
                <Button type="button" variant="secondary" size="md" onClick={handleReset}>
                  Reset
                </Button>
              </div>
            </form>
          </CardContent>
        </Card>

        {error && <Alert variant="error">{error}</Alert>}

        <Card>
          <CardContent className="p-0">
            {loading ? (
              <div className="space-y-2 p-5">
                <Skeleton className="h-9 w-full" />
                <Skeleton className="h-9 w-full" />
                <Skeleton className="h-9 w-full" />
              </div>
            ) : items.length === 0 ? (
              <div className="p-6">
                <EmptyState
                  icon={<Activity className="h-5 w-5" />}
                  title="No matching usage logs"
                  description="Adjust your filters or send a request through the Central AI Gateway."
                />
              </div>
            ) : (
              <>
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-zinc-800/80 text-[11px] uppercase tracking-wider text-zinc-500">
                      <tr>
                        <th className="px-4 py-3 font-medium">Timestamp (UTC)</th>
                        <th className="px-4 py-3 font-medium">Provider / Model</th>
                        <th className="px-4 py-3 font-medium text-right">In / Out / Cache</th>
                        <th className="px-4 py-3 font-medium text-right">Cost</th>
                        <th className="px-4 py-3 font-medium">Status</th>
                        <th className="px-4 py-3 font-medium text-right">Latency</th>
                        <th className="px-4 py-3 font-medium text-right">Details</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-zinc-800/60">
                      {items.map((row) => (
                        <tr key={row.id} className="hover:bg-zinc-900/50">
                          <td className="whitespace-nowrap px-4 py-3 font-mono text-zinc-400">
                            {formatDateTime(row.created_at)}
                          </td>
                          <td className="px-4 py-3">
                            <div className="font-medium text-zinc-200">
                              {providerLabel(row.provider)}
                            </div>
                            <div className="font-mono text-[11px] text-zinc-400">
                              {row.model_name}
                            </div>
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-zinc-300">
                            {formatNumber(row.input_tokens)} / {formatNumber(row.output_tokens)} /{" "}
                            {formatNumber(row.cached_input_tokens)}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right font-mono">
                            {row.cost_status === "complete" ? (
                              <span className="text-emerald-300">
                                {formatCurrency(row.cost_amount, row.currency ?? "USD")}
                              </span>
                            ) : (
                              <Badge variant="warning">incomplete</Badge>
                            )}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3">
                            <Badge variant={row.request_status === "success" ? "success" : "danger"}>
                              {row.request_status}
                              {row.status_code ? ` · ${row.status_code}` : ""}
                            </Badge>
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-zinc-400">
                            {formatLatency(row.latency_ms)}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right">
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => setSelected(row)}
                              aria-label="Inspect usage log"
                            >
                              <Eye className="h-3.5 w-3.5" />
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="flex items-center justify-between border-t border-zinc-800/80 px-4 py-3 text-xs text-zinc-400">
                  <span className="font-mono">
                    Showing {pageStart}–{pageEnd} of {formatNumber(total)}
                  </span>
                  <div className="flex items-center gap-2">
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={offset === 0}
                      onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                    >
                      <ChevronLeft className="h-3.5 w-3.5" />
                      Prev
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={offset + PAGE_SIZE >= total}
                      onClick={() => setOffset(offset + PAGE_SIZE)}
                    >
                      Next
                      <ChevronRight className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              </>
            )}
          </CardContent>
        </Card>
      </div>

      <Modal
        open={selected !== null}
        onClose={() => setSelected(null)}
        title="Usage Log Telemetry & Pricing Snapshot"
        description={selected ? `${providerLabel(selected.provider)} · ${selected.model_name}` : ""}
      >
        {selected && (
          <div className="space-y-4 text-xs">
            <div className="grid grid-cols-2 gap-3 rounded-lg border border-zinc-800 bg-zinc-950 p-3 font-mono">
              <div>
                <div className="text-zinc-500">Usage Source</div>
                <div className="text-zinc-200">{selected.usage_source}</div>
              </div>
              <div>
                <div className="text-zinc-500">Cost Status</div>
                <div className="text-zinc-200">{selected.cost_status}</div>
              </div>
              <div>
                <div className="text-zinc-500">Provider Request ID</div>
                <div className="truncate text-zinc-200">{selected.request_id ?? "—"}</div>
              </div>
              <div>
                <div className="text-zinc-500">Total Tokens</div>
                <div className="text-zinc-200">{formatNumber(selected.total_tokens)}</div>
              </div>
            </div>

            <div>
              <div className="mb-1.5 font-medium text-zinc-300">Immutable Pricing Snapshot</div>
              <pre className="max-h-60 overflow-auto rounded-lg border border-zinc-800 bg-zinc-950 p-3 font-mono text-[11px] text-zinc-300">
                {selected.pricing_snapshot
                  ? JSON.stringify(selected.pricing_snapshot, null, 2)
                  : "No pricing snapshot recorded (missing pricing at request time)."}
              </pre>
            </div>
          </div>
        )}
      </Modal>
    </DashboardShell>
  );
}
