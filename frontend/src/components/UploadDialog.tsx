import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileSpreadsheet, FlaskConical, Upload } from "lucide-react";
import { type DragEvent, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/overlay";
import { Alert, Field, Input, Select, Textarea } from "@/components/ui/primitives";
import { api, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useMeta } from "@/lib/hooks";
import type { Dataset } from "@/lib/types";
import { cn, formatBytes } from "@/lib/utils";

const ACCEPT = ".csv,.tsv,.txt,.xlsx,.json,.ndjson,.jsonl";
const ENCODING_LABEL: Record<string, string> = {
  auto: "Detect automatically",
  "windows-1250": "Windows-1250 (Central European)",
  "windows-1251": "Windows-1251 (Cyrillic)",
  "windows-1252": "Windows-1252 (Western European)",
};

/** Loads the bundled synthetic dataset and opens it. */
export function useAddSample() {
  const { id, path } = useWorkspace();
  const qc = useQueryClient();
  const navigate = useNavigate();
  return useMutation({
    mutationFn: () => api<Dataset>(path("/datasets/sample"), { method: "POST" }),
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ["ws", id] });
      navigate(`/app/datasets/${d.id}`);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
}

export function SampleButton({ variant = "outline" }: { variant?: "outline" | "ghost" }) {
  const add = useAddSample();
  return (
    <Button variant={variant} loading={add.isPending} onClick={() => add.mutate()}>
      <FlaskConical /> Try sample data
    </Button>
  );
}

export function UploadDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const { id, path } = useWorkspace();
  const meta = useMeta();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [over, setOver] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [options, setOptions] = useState({ has_header: true, encoding: "auto", delimiter: "auto", sheet: "" });
  const limit = meta.data?.limits.max_upload_mb;
  const tooLarge = Boolean(file && limit && file.size > limit * 1024 * 1024);
  const isExcel = /\.xlsx$/i.test(file?.name ?? "");
  const isJson = /\.(json|ndjson|jsonl)$/i.test(file?.name ?? "");

  const upload = useMutation({
    mutationFn: () => {
      const form = new FormData();
      // The file goes last, so the server has read every option before the data arrives.
      for (const [k, v] of Object.entries({ name, description, ...options })) form.append(k, String(v));
      form.append("file", file as File);
      return api<Dataset>(path("/datasets"), { form });
    },
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ["ws", id] });
      onOpenChange(false);
      setFile(null);
      setName("");
      setDescription("");
      navigate(`/app/datasets/${d.id}`);
    },
  });

  const choose = (f: File | undefined) => {
    if (!f) return;
    upload.reset();
    setFile(f);
    setName((current) => current || f.name.replace(/\.[^.]+$/, ""));
  };
  const drop = (e: DragEvent) => {
    e.preventDefault();
    setOver(false);
    choose(e.dataTransfer.files[0]);
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !upload.isPending && onOpenChange(o)}>
      <DialogContent title="Upload a dataset" description="Your file is stored unchanged. DataPilot works on a separate copy.">
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (file && !tooLarge) upload.mutate();
          }}
        >
          <button
            type="button"
            onClick={() => input.current?.click()}
            onDragOver={(e) => {
              e.preventDefault();
              setOver(true);
            }}
            onDragLeave={() => setOver(false)}
            onDrop={drop}
            className={cn("flex w-full cursor-pointer flex-col items-center gap-1 rounded-lg border border-dashed px-4 py-8 text-sm", over ? "border-accent bg-accent/10" : "border-input hover:bg-muted/60")}
          >
            {file ? <FileSpreadsheet className="size-6 text-muted-foreground" aria-hidden /> : <Upload className="size-6 text-muted-foreground" aria-hidden />}
            <span className="max-w-full truncate font-medium">{file ? file.name : "Choose a file or drop it here"}</span>
            <span className="text-xs text-muted-foreground">{file ? `${formatBytes(file.size)} · click to change` : `CSV, XLSX or JSON${limit ? `, up to ${limit} MB` : ""}`}</span>
          </button>
          <input ref={input} type="file" accept={ACCEPT} className="sr-only" tabIndex={-1} aria-label="Dataset file" onChange={(e) => choose(e.target.files?.[0])} />
          {tooLarge && <Alert tone="error">This file is larger than {limit} MB.</Alert>}
          <Field label="Name" htmlFor="ds-name">
            <Input id="ds-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} placeholder="Same as the file" />
          </Field>
          <Field label="Description (optional)" htmlFor="ds-description">
            <Textarea id="ds-description" className="min-h-16" value={description} onChange={(e) => setDescription(e.target.value)} maxLength={2000} />
          </Field>
          {!isJson && (
            <details className="text-sm">
              <summary className="cursor-pointer text-accent">Import options</summary>
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                <label className="flex items-center gap-2 sm:col-span-2">
                  <input type="checkbox" checked={options.has_header} onChange={(e) => setOptions({ ...options, has_header: e.target.checked })} />
                  The first row contains column names
                </label>
                {isExcel ? (
                  <Field label="Sheet" htmlFor="ds-sheet" hint="Empty = the first sheet with data">
                    <Input id="ds-sheet" value={options.sheet} onChange={(e) => setOptions({ ...options, sheet: e.target.value })} />
                  </Field>
                ) : (
                  <>
                    <Field label="Separator" htmlFor="ds-delimiter">
                      <Select id="ds-delimiter" value={options.delimiter} onChange={(e) => setOptions({ ...options, delimiter: e.target.value })}>
                        {(meta.data?.import.delimiters ?? ["auto"]).map((d) => (
                          <option key={d} value={d}>
                            {d === "auto" ? "Detect automatically" : d}
                          </option>
                        ))}
                      </Select>
                    </Field>
                    <Field label="Text encoding" htmlFor="ds-encoding">
                      <Select id="ds-encoding" value={options.encoding} onChange={(e) => setOptions({ ...options, encoding: e.target.value })}>
                        {(meta.data?.import.encodings ?? ["auto"]).map((d) => (
                          <option key={d} value={d}>
                            {ENCODING_LABEL[d] ?? d.toUpperCase()}
                          </option>
                        ))}
                      </Select>
                    </Field>
                  </>
                )}
              </div>
            </details>
          )}
          {upload.isError && <Alert tone="error">{errorMessage(upload.error)}</Alert>}
          <div className="flex justify-end">
            <Button type="submit" loading={upload.isPending} disabled={!file || tooLarge}>
              {upload.isPending ? "Uploading" : "Upload"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
