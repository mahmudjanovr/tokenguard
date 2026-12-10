"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Ban, Check, Copy, KeyRound, Plus } from "lucide-react";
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
  Skeleton,
} from "@/components/ui/primitives";
import { ApiError, gatewayKeysApi } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { GatewayKeyResponse } from "@/types/api";

export default function GatewayKeysPage() {
  const [keys, setKeys] = useState<GatewayKeyResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);

  // Ephemeral one-time raw key display (never stored in localStorage)
  const [revealedKey, setRevealedKey] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);

  const loadKeys = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setKeys(await gatewayKeysApi.list());
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load gateway keys.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadKeys();
  }, [loadKeys]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const created = await gatewayKeysApi.create({
        name: name.trim(),
        scopes: ["gateway:invoke"],
      });
      setCreateOpen(false);
      setName("");
      setRevealedKey(created.raw_key);
      setCopied(false);
      await loadKeys();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to create gateway key.");
    } finally {
      setSaving(false);
    }
  };

  const handleCopy = async () => {
    if (!revealedKey) return;
    await navigator.clipboard.writeText(revealedKey);
    setCopied(true);
  };

  const handleRevoke = async (id: string) => {
    setRevokingId(id);
    setError(null);
    try {
      await gatewayKeysApi.revoke(id);
      await loadKeys();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to revoke gateway key.");
    } finally {
      setRevokingId(null);
    }
  };

  return (
    <DashboardShell
      title="Gateway Keys"
      description="Virtual TokenGuard API keys (SHA-256 hashed) for authenticating client apps to the Central AI Gateway"
      actions={
        <Button size="sm" onClick={() => setCreateOpen(true)}>
          <Plus className="h-3.5 w-3.5" />
          Issue key
        </Button>
      }
    >
      <div className="space-y-6">
        {error && <Alert variant="error">{error}</Alert>}

        {revealedKey && (
          <Alert variant="warning" title="Copy your new gateway key now — it will not be shown again">
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <code className="rounded-md border border-amber-500/30 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-amber-200 break-all">
                {revealedKey}
              </code>
              <Button variant="secondary" size="sm" onClick={handleCopy}>
                {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
                {copied ? "Copied" : "Copy"}
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setRevealedKey(null)}>
                Dismiss
              </Button>
            </div>
          </Alert>
        )}

        <Card>
          <CardHeader>
            <div>
              <CardTitle>Issued Virtual Keys</CardTitle>
              <CardDescription>
                Authenticate to POST /api/v1/gateway/chat/completions with Authorization: Bearer tg_live_...
              </CardDescription>
            </div>
          </CardHeader>
          <CardContent className="p-0">
            {loading ? (
              <div className="space-y-2 p-5">
                <Skeleton className="h-10 w-full" />
                <Skeleton className="h-10 w-full" />
              </div>
            ) : keys.length === 0 ? (
              <div className="p-6">
                <EmptyState
                  icon={<KeyRound className="h-5 w-5" />}
                  title="No gateway keys issued"
                  description="Issue a scoped virtual API key so your applications never touch raw provider keys."
                  action={
                    <Button size="sm" onClick={() => setCreateOpen(true)}>
                      <Plus className="h-3.5 w-3.5" /> Issue key
                    </Button>
                  }
                />
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-zinc-800/80 text-[11px] uppercase tracking-wider text-zinc-500">
                    <tr>
                      <th className="px-5 py-3 font-medium">Name</th>
                      <th className="px-5 py-3 font-medium">Prefix</th>
                      <th className="px-5 py-3 font-medium">Scopes</th>
                      <th className="px-5 py-3 font-medium">Status</th>
                      <th className="px-5 py-3 font-medium">Last Used</th>
                      <th className="px-5 py-3 font-medium text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-800/60">
                    {keys.map((k) => (
                      <tr key={k.id} className="hover:bg-zinc-900/50">
                        <td className="px-5 py-3 font-medium text-zinc-100">{k.name}</td>
                        <td className="px-5 py-3 font-mono text-zinc-400">{k.key_prefix}…</td>
                        <td className="px-5 py-3">
                          <div className="flex flex-wrap gap-1">
                            {k.scopes.map((s) => (
                              <Badge key={s} variant="info">
                                {s}
                              </Badge>
                            ))}
                          </div>
                        </td>
                        <td className="px-5 py-3">
                          <Badge variant={k.is_active && !k.revoked_at ? "success" : "danger"}>
                            {k.is_active && !k.revoked_at ? "Active" : "Revoked"}
                          </Badge>
                        </td>
                        <td className="px-5 py-3 font-mono text-zinc-500">
                          {formatDateTime(k.last_used_at)}
                        </td>
                        <td className="px-5 py-3 text-right">
                          {k.is_active && !k.revoked_at ? (
                            <Button
                              variant="danger"
                              size="sm"
                              loading={revokingId === k.id}
                              onClick={() => handleRevoke(k.id)}
                            >
                              <Ban className="h-3.5 w-3.5" />
                              Revoke
                            </Button>
                          ) : (
                            <span className="font-mono text-[11px] text-zinc-500">
                              Revoked {formatDateTime(k.revoked_at)}
                            </span>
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
      </div>

      <Modal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title="Issue Gateway API Key"
        description="The raw key is returned once and stored strictly as a SHA-256 hash."
      >
        <form onSubmit={handleCreate} className="space-y-4">
          <div>
            <Label htmlFor="gw-key-name">Key Name</Label>
            <Input
              id="gw-key-name"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Local CLI / Backend Worker"
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={saving}>
              Generate Key
            </Button>
          </div>
        </form>
      </Modal>
    </DashboardShell>
  );
}
