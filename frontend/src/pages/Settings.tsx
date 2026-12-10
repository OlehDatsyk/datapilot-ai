import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { toast } from "sonner";
import { ErrorState, Pagination, Spinner } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Alert, Card, CardContent, CardDescription, CardHeader, CardTitle, Field, Input, PageHeader, Progress, Select } from "@/components/ui/primitives";
import { api, errorMessage } from "@/lib/api";
import { useAuth, useWorkspace } from "@/lib/auth";
import { useDocumentTitle, useMeta } from "@/lib/hooks";
import type { AuditEvent, Member, Role, Usage } from "@/lib/types";
import { formatBytes, formatDate, formatNumber, humanize } from "@/lib/utils";
import { passwordProblems } from "./Auth";

const detailText = (v: unknown): string =>
  Array.isArray(v)
    ? v.map((x) => (typeof x === "object" ? JSON.stringify(x) : humanize(String(x)).toLowerCase())).join(", ")
    : typeof v === "object"
      ? JSON.stringify(v)
      : String(v);

const LIMIT_LABELS: Record<string, string> = {
  max_upload_mb: "File size (MB)",
  max_rows: "Rows per dataset",
  max_columns: "Columns per dataset",
  max_transform_steps: "Cleaning steps at once",
  max_versions_per_dataset: "Versions per dataset",
  max_datasets: "Datasets",
  max_storage_mb: "Storage (MB)",
};

function WorkspaceTab() {
  const { workspace, path, can } = useWorkspace();
  const { reload } = useAuth();
  const navigate = useNavigate();
  const [name, setName] = useState(workspace.name);
  const [deleting, setDeleting] = useState(false);
  const [confirmName, setConfirmName] = useState("");
  const save = useMutation({
    mutationFn: (body: { name?: string; ai_enabled?: boolean; ai_share_values?: boolean }) => api(path(""), { method: "PATCH", body }),
    onSuccess: async () => {
      await reload();
      toast.success("Workspace updated");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: () => api(path(""), { method: "DELETE" }),
    onSuccess: async () => {
      await reload();
      navigate("/app");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const admin = can("admin");
  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle>Workspace</CardTitle>
        </CardHeader>
        <CardContent>
          <form
            className="flex max-w-lg items-end gap-2"
            onSubmit={(e: FormEvent) => {
              e.preventDefault();
              save.mutate({ name });
            }}
          >
            <Field label="Name" htmlFor="ws-name" className="flex-1">
              <Input id="ws-name" value={name} onChange={(e) => setName(e.target.value)} disabled={!admin} maxLength={120} />
            </Field>
            {admin && (
              <Button type="submit" loading={save.isPending} disabled={!name.trim() || name === workspace.name}>
                Save
              </Button>
            )}
          </form>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>AI features</CardTitle>
          <CardDescription>
            With an AI provider configured on the server, questions and reports may send column names, summary statistics and computed results to it. Whole
            files are never sent. Without AI, the built-in analyst answers.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={workspace.ai_enabled} disabled={!admin || save.isPending} onChange={(e) => save.mutate({ ai_enabled: e.target.checked })} />
            Allow AI in this workspace
          </label>
          <label className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-1"
              checked={workspace.ai_share_values}
              disabled={!admin || !workspace.ai_enabled || save.isPending}
              onChange={(e) => save.mutate({ ai_share_values: e.target.checked })}
            />
            <span>
              Share text values from cells, such as category names
              <span className="block text-xs text-muted-foreground">When off, they are replaced by codes before anything is sent, and translated back in the answer.</span>
            </span>
          </label>
        </CardContent>
      </Card>
      {can("owner") && (
        <Card className="border-danger/30">
          <CardHeader>
            <CardTitle className="text-danger">Delete workspace</CardTitle>
            <CardDescription>Deletes every dataset, uploaded file, chart, conversation and report in this workspace.</CardDescription>
          </CardHeader>
          <CardContent>
            <Button variant="destructive" onClick={() => setDeleting(true)}>
              <Trash2 /> Delete workspace
            </Button>
          </CardContent>
        </Card>
      )}
      <Dialog open={deleting} onOpenChange={setDeleting}>
        <DialogContent title="Delete this workspace?" description={`Type “${workspace.name}” to confirm. This cannot be undone.`}>
          <div className="space-y-3">
            <Input value={confirmName} onChange={(e) => setConfirmName(e.target.value)} aria-label="Workspace name" />
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setDeleting(false)}>
                Cancel
              </Button>
              <Button variant="destructive" disabled={confirmName !== workspace.name} loading={remove.isPending} onClick={() => remove.mutate()}>
                Delete permanently
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function MembersTab() {
  const { id, path, can } = useWorkspace();
  const { user } = useAuth();
  const qc = useQueryClient();
  const members = useQuery({ queryKey: ["ws", id, "members"], queryFn: () => api<Member[]>(path("/members")) });
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const onDone = () => qc.invalidateQueries({ queryKey: ["ws", id, "members"] });
  const add = useMutation({
    mutationFn: () => api(path("/members"), { body: { email, role } }),
    onSuccess: () => {
      onDone();
      setEmail("");
      toast.success("Member added");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const change = useMutation({
    mutationFn: ({ memberId, role }: { memberId: string; role: Role }) => api(path(`/members/${memberId}`), { method: "PATCH", body: { role } }),
    onSuccess: onDone,
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (memberId: string) => api(path(`/members/${memberId}`), { method: "DELETE" }),
    onSuccess: () => {
      onDone();
      toast.success("Member removed");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  if (members.isPending) return <Spinner />;
  if (members.isError) return <ErrorState error={members.error} />;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Members</CardTitle>
        <CardDescription>
          Members upload, clean and analyse data. Admins also manage members, any dataset and the audit log. Owners manage everything.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {can("admin") && (
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              add.mutate();
            }}
          >
            <Field label="Email of a registered user" htmlFor="member-email" className="min-w-56 flex-1">
              <Input id="member-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
            </Field>
            <Field label="Role" htmlFor="member-role">
              <Select id="member-role" value={role} onChange={(e) => setRole(e.target.value as Role)}>
                <option value="member">Member</option>
                {can("owner") && <option value="admin">Admin</option>}
                {can("owner") && <option value="owner">Owner</option>}
              </Select>
            </Field>
            <Button type="submit" loading={add.isPending} disabled={!email}>
              Add member
            </Button>
          </form>
        )}
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted-foreground">
              <tr>
                <th className="py-2 font-medium">Member</th>
                <th className="py-2 font-medium">Role</th>
                <th className="py-2 font-medium">Since</th>
                <th className="py-2" />
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {members.data.map((m) => (
                <tr key={m.id}>
                  <td className="py-2">
                    <p className="font-medium text-foreground">{m.full_name || m.email}</p>
                    <p className="text-xs text-muted-foreground">{m.email}</p>
                  </td>
                  <td className="py-2">
                    {can("owner") && m.user_id !== user?.id ? (
                      <Select className="w-32" value={m.role} onChange={(e) => change.mutate({ memberId: m.id, role: e.target.value as Role })} aria-label={`Role of ${m.email}`}>
                        <option value="member">Member</option>
                        <option value="admin">Admin</option>
                        <option value="owner">Owner</option>
                      </Select>
                    ) : (
                      <span className="capitalize">{m.role}</span>
                    )}
                  </td>
                  <td className="py-2 text-muted-foreground">{formatDate(m.created_at)}</td>
                  <td className="py-2 text-right">
                    {(m.user_id === user?.id || (can("admin") && (m.role === "member" || can("owner")))) && (
                      <Button size="sm" variant="ghost" onClick={() => remove.mutate(m.id)} aria-label={m.user_id === user?.id ? "Leave workspace" : `Remove ${m.email}`}>
                        {m.user_id === user?.id ? "Leave" : <Trash2 />}
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </CardContent>
    </Card>
  );
}

function AuditTab() {
  const { id, path } = useWorkspace();
  const [offset, setOffset] = useState(0);
  const audit = useQuery({
    queryKey: ["ws", id, "audit", offset],
    queryFn: () => api<{ total: number; items: AuditEvent[] }>(path(`/audit?limit=50&offset=${offset}`)),
  });
  if (audit.isPending) return <Spinner />;
  if (audit.isError) return <ErrorState error={audit.error} />;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Audit log</CardTitle>
        <CardDescription>Security-relevant actions in this workspace. Secrets are never recorded.</CardDescription>
      </CardHeader>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="border-y border-border text-left text-xs text-muted-foreground">
            <tr>
              <th className="px-4 py-2 font-medium">When</th>
              <th className="px-4 py-2 font-medium">Who</th>
              <th className="px-4 py-2 font-medium">Action</th>
              <th className="px-4 py-2 font-medium">Details</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {audit.data.items.map((e) => (
              <tr key={e.id} className="align-top">
                <td className="whitespace-nowrap px-4 py-2 text-muted-foreground">{formatDate(e.created_at)}</td>
                <td className="px-4 py-2">{e.actor ?? "system"}</td>
                <td className="px-4 py-2 font-mono text-xs">{e.action}</td>
                <td className="max-w-md break-words px-4 py-2 text-xs text-foreground/80">
                  {Object.entries(e.details ?? {})
                    .map(([k, v]) => `${humanize(k)}: ${detailText(v)}`)
                    .join(" · ") || "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="px-4 pb-4">
        <Pagination total={audit.data.total} limit={50} offset={offset} onChange={setOffset} />
      </div>
    </Card>
  );
}

function UsageTab() {
  const { id, path } = useWorkspace();
  const meta = useMeta();
  const usage = useQuery({ queryKey: ["ws", id, "usage"], queryFn: () => api<Usage>(path("/usage")) });
  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle>Usage</CardTitle>
          <CardDescription>Daily counters reset at midnight UTC.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {usage.data &&
            (
              [
                ["Uploads today", usage.data.uploads],
                ["Reports today", usage.data.reports],
                ["AI requests today", usage.data.ai_requests],
                ["Datasets", usage.data.datasets],
                ["Storage", usage.data.storage_bytes],
              ] as const
            ).map(([label, u]) => (
              <div key={label}>
                <div className="mb-1 flex justify-between text-sm">
                  <span>{label}</span>
                  <span className="tabular-nums text-foreground/80">
                    {label === "Storage" ? `${formatBytes(u.used)} of ${formatBytes(u.limit)}` : `${formatNumber(u.used)} of ${formatNumber(u.limit)}`}
                  </span>
                </div>
                <Progress value={u.limit ? u.used / u.limit : 0} tone={u.used >= u.limit ? "red" : u.used / u.limit > 0.8 ? "amber" : "indigo"} label={label} />
              </div>
            ))}
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>AI provider</CardTitle>
          <CardDescription>{meta.data?.ai.message ?? "Loading…"}</CardDescription>
        </CardHeader>
      </Card>
      {meta.data && (
        <Card>
          <CardHeader>
            <CardTitle>Limits</CardTitle>
          </CardHeader>
          <CardContent>
            <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
              {Object.entries(meta.data.limits).map(([k, v]) => (
                <div key={k} className="flex justify-between border-b border-border py-1">
                  <dt className="text-foreground/80">{LIMIT_LABELS[k] ?? humanize(k)}</dt>
                  <dd className="tabular-nums">{formatNumber(v)}</dd>
                </div>
              ))}
            </dl>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function ProfileTab() {
  const { user, reload } = useAuth();
  const [name, setName] = useState(user?.full_name ?? "");
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const problems = passwordProblems(next);
  const save = useMutation({
    mutationFn: () => api("/api/auth/me", { method: "PATCH", body: { full_name: name } }),
    onSuccess: async () => {
      await reload();
      toast.success("Profile saved");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const change = useMutation({
    mutationFn: () => api("/api/auth/change-password", { body: { current_password: current, new_password: next } }),
    onSuccess: () => {
      setCurrent("");
      setNext("");
      toast.success("Password changed. Other sessions were signed out.");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <Card>
        <CardHeader>
          <CardTitle>Profile</CardTitle>
          <CardDescription>{user?.email}</CardDescription>
        </CardHeader>
        <CardContent>
          <form
            className="space-y-3"
            onSubmit={(e) => {
              e.preventDefault();
              save.mutate();
            }}
          >
            <Field label="Full name" htmlFor="full-name">
              <Input id="full-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} />
            </Field>
            <Button type="submit" loading={save.isPending}>
              Save
            </Button>
          </form>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>Change password</CardTitle>
        </CardHeader>
        <CardContent>
          <form
            className="space-y-3"
            onSubmit={(e) => {
              e.preventDefault();
              if (!problems.length) change.mutate();
            }}
          >
            <Field label="Current password" htmlFor="current">
              <Input id="current" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
            </Field>
            <Field label="New password" htmlFor="new" error={next && problems.length ? `Needs ${problems.join(" and ")}.` : null}>
              <Input id="new" type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
            </Field>
            <Button type="submit" loading={change.isPending} disabled={!current || problems.length > 0}>
              Change password
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}

export default function Settings() {
  useDocumentTitle("Settings");
  const { can } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "workspace";
  return (
    <>
      <PageHeader title="Settings" />
      {!can("admin") && (
        <Alert tone="info" className="mb-4">
          You are a member of this workspace. Some settings can only be changed by admins and owners.
        </Alert>
      )}
      <Tabs value={tab} onValueChange={(v) => setParams({ tab: v }, { replace: true })}>
        <TabsList>
          <TabsTrigger value="workspace">Workspace</TabsTrigger>
          <TabsTrigger value="members">Members</TabsTrigger>
          {can("admin") && <TabsTrigger value="audit">Audit log</TabsTrigger>}
          <TabsTrigger value="usage">Usage & limits</TabsTrigger>
          <TabsTrigger value="profile">Profile</TabsTrigger>
        </TabsList>
        <TabsContent value="workspace" className="mt-4">
          <WorkspaceTab />
        </TabsContent>
        <TabsContent value="members" className="mt-4">
          <MembersTab />
        </TabsContent>
        {can("admin") && (
          <TabsContent value="audit" className="mt-4">
            <AuditTab />
          </TabsContent>
        )}
        <TabsContent value="usage" className="mt-4">
          <UsageTab />
        </TabsContent>
        <TabsContent value="profile" className="mt-4">
          <ProfileTab />
        </TabsContent>
      </Tabs>
    </>
  );
}
