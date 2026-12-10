import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Columns3, Search } from "lucide-react";
import { useState } from "react";
import { DataTable, ErrorState, KindMark, Pagination, Spinner } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/overlay";
import { Input } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useDebounced } from "@/lib/hooks";
import type { Dataset, RowsPage, Version } from "@/lib/types";
import { cn, formatNumber } from "@/lib/utils";

const LIMIT = 50;

export default function DataTab({ dataset, version }: { dataset: Dataset; version: Version }) {
  const { id, path } = useWorkspace();
  const names = version.columns.map((c) => c.name);
  const [chosen, setChosen] = useState<string[]>(() => names.slice(0, 30));
  const [picking, setPicking] = useState(false);
  const [find, setFind] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState<{ column: string; descending: boolean } | null>(null);
  const term = useDebounced(search, 400);

  const query = new URLSearchParams({ version_id: version.id, limit: String(LIMIT), offset: String(offset), search: term });
  if (sort) {
    query.set("sort", sort.column);
    query.set("descending", String(sort.descending));
  }
  if (chosen.length < names.length) names.filter((n) => chosen.includes(n)).forEach((c) => query.append("columns", c));
  const rows = useQuery({
    queryKey: ["ws", id, "dataset", dataset.id, "rows", query.toString()],
    queryFn: () => api<RowsPage>(path(`/datasets/${dataset.id}/rows?${query}`)),
    placeholderData: keepPreviousData,
  });

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative w-full max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-2.5 size-4 text-muted-foreground" aria-hidden />
          <Input
            type="search"
            className="pl-9"
            placeholder="Find rows containing…"
            aria-label="Search rows"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setOffset(0);
            }}
          />
        </div>
        <Button variant="outline" onClick={() => setPicking(true)}>
          <Columns3 /> Columns {chosen.length < names.length && `(${chosen.length} of ${names.length})`}
        </Button>
        {sort && (
          <Button variant="ghost" onClick={() => setSort(null)}>
            Clear sorting
          </Button>
        )}
        <span className={cn("ml-auto text-sm text-muted-foreground", rows.isFetching && "opacity-60")} role="status">
          {rows.data && (term ? `${formatNumber(rows.data.matching)} of ${formatNumber(rows.data.total)} rows match` : `${formatNumber(rows.data.total)} rows`)}
        </span>
      </div>
      {rows.isPending ? (
        <Spinner />
      ) : rows.isError ? (
        <ErrorState error={rows.error} retry={() => void rows.refetch()} />
      ) : (
        <>
          <DataTable
            columns={rows.data.columns}
            rows={rows.data.rows}
            firstRow={rows.data.offset + 1}
            sort={sort}
            onSort={(column) => {
              setSort((s) => (s?.column === column ? (s.descending ? null : { column, descending: true }) : { column, descending: false }));
              setOffset(0);
            }}
          />
          <Pagination total={rows.data.matching} limit={LIMIT} offset={offset} onChange={setOffset} />
        </>
      )}
      <Dialog open={picking} onOpenChange={setPicking}>
        <DialogContent title="Choose columns" description="This only changes what you see. No data is removed.">
          <div className="mb-3 flex gap-2">
            <Input placeholder="Find a column" value={find} onChange={(e) => setFind(e.target.value)} aria-label="Find a column" />
            <Button variant="outline" onClick={() => setChosen(names)}>
              Show all
            </Button>
          </div>
          <ul className="max-h-80 overflow-y-auto">
            {version.columns
              .filter((c) => c.name.toLowerCase().includes(find.toLowerCase()))
              .map((c) => (
                <li key={c.name}>
                  <label className="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-sm hover:bg-muted">
                    <input
                      type="checkbox"
                      checked={chosen.includes(c.name)}
                      disabled={chosen.length === 1 && chosen[0] === c.name}
                      onChange={(e) => setChosen(e.target.checked ? [...chosen, c.name] : chosen.filter((n) => n !== c.name))}
                    />
                    <span className="min-w-0 flex-1 truncate">{c.name}</span>
                    <KindMark kind={c.type} />
                  </label>
                </li>
              ))}
          </ul>
        </DialogContent>
      </Dialog>
    </div>
  );
}
