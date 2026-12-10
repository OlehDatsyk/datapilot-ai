import { Link } from "react-router";
import { Logo } from "@/components/AppShell";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth";
import { useDocumentTitle, useMeta, usePublicConfig } from "@/lib/hooks";

/** An example of an answer, drawn with the sample dataset's real figures. */
function ExampleAnswer() {
  const rows: [string, number][] = [
    ["North", 26368.48],
    ["East", 23376.51],
    ["South", 21546.5],
    ["West", 14944.92],
  ];
  return (
    <figure className="rounded-xl border border-border bg-card p-6 shadow-sm">
      <p className="text-lg font-semibold">Which region has the highest revenue?</p>
      <p className="mt-2">North has the highest sum of revenue: 26,368.48 (30.0% of the total).</p>
      <ul className="mt-5 space-y-2.5 text-sm">
        {rows.map(([name, value]) => (
          <li key={name} className="grid grid-cols-[3.5rem_1fr_5.5rem] items-center gap-3">
            <span>{name}</span>
            <span className="h-4 rounded-r-[4px] bg-[var(--chart-1)]" style={{ width: `${(value / rows[0][1]) * 100}%` }} aria-hidden />
            <span className="text-right tabular-nums text-muted-foreground">{value.toLocaleString("en-US", { minimumFractionDigits: 2 })}</span>
          </li>
        ))}
      </ul>
      <figcaption className="mt-5 text-xs text-muted-foreground">From the included sample: 1,476 synthetic shop orders. Rows with a missing or misspelt region are listed separately in the app.</figcaption>
    </figure>
  );
}

const PARTS = [
  ["See what is in a file", "Column types, gaps, duplicates and unusual values are found on upload. The quality score shows exactly how it was calculated."],
  ["Clean it without losing anything", "Preview each step on the full data before you apply it. The original file and every earlier version are kept."],
  ["Chart all of it", "Six chart types with grouping and filters. Rows that cannot be plotted are counted, not hidden."],
  ["Ask and report", "Questions become checked calculations, with or without an AI provider. Reports export to PDF, data to Excel and CSV."],
];

export default function Landing() {
  useDocumentTitle("");
  const { status } = useAuth();
  const config = usePublicConfig();
  const meta = useMeta();
  const open = config.data?.registration_enabled !== false;
  const signedIn = status === "authenticated";
  return (
    <div className="min-h-screen bg-background">
      <header className="mx-auto flex max-w-6xl items-center justify-between px-5 py-5">
        <Logo />
        <nav className="flex gap-2">
          {signedIn ? (
            <Button asChild>
              <Link to="/app">Open app</Link>
            </Button>
          ) : (
            <Button variant="ghost" asChild>
              <Link to="/login">Sign in</Link>
            </Button>
          )}
        </nav>
      </header>
      <main className="mx-auto max-w-6xl px-5 pb-20">
        <section className="grid items-center gap-12 py-12 lg:grid-cols-[1.1fr_1fr] lg:py-20">
          <div>
            <h1 className="text-balance text-4xl font-semibold tracking-tight sm:text-5xl">Answers from your spreadsheet, with the working shown</h1>
            <p className="mt-5 max-w-xl text-pretty text-lg text-muted-foreground">
              Upload a CSV, Excel or JSON file{meta.data && ` of up to ${meta.data.limits.max_upload_mb} MB`}. Clean it, chart it and ask questions in plain language. Every number is calculated from your rows.
            </p>
            {!signedIn && (
              <div className="mt-8 flex flex-wrap gap-3">
                {open && (
                  <Button size="lg" asChild>
                    <Link to="/register">Create an account</Link>
                  </Button>
                )}
                <Button size="lg" variant="outline" asChild>
                  <Link to="/login">Sign in</Link>
                </Button>
              </div>
            )}
          </div>
          <ExampleAnswer />
        </section>
        <section className="grid gap-x-12 gap-y-8 border-t border-border pt-12 sm:grid-cols-2">
          {PARTS.map(([title, text]) => (
            <div key={title}>
              <h2 className="font-semibold">{title}</h2>
              <p className="mt-1.5 max-w-md text-pretty text-muted-foreground">{text}</p>
            </div>
          ))}
        </section>
      </main>
    </div>
  );
}
