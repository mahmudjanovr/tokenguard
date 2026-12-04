export default function HomePage() {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center px-6">
      <div className="w-full max-w-xl rounded-xl border border-zinc-800/80 bg-zinc-900/50 p-8 shadow-2xl">
        <div className="flex items-center justify-between border-b border-zinc-800/80 pb-4">
          <div className="flex items-center gap-2.5">
            <span className="h-2.5 w-2.5 rounded-full bg-emerald-400" />
            <h1 className="text-lg font-semibold tracking-tight text-zinc-100">
              TokenGuard
            </h1>
          </div>
          <span className="rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-0.5 font-mono text-xs text-zinc-400">
            v0.1.0
          </span>
        </div>

        <p className="mt-5 text-sm leading-relaxed text-zinc-400">
          AI Token Monitoring &amp; Control System. Project workspace initialized
          and ready for architecture review before implementing gateway,
          provider adapters, and budget enforcement modules.
        </p>

        <div className="mt-6 grid grid-cols-2 gap-3 text-xs text-zinc-400">
          <div className="rounded-lg border border-zinc-800/80 bg-zinc-950/60 p-3">
            <div className="font-medium text-zinc-200">Frontend</div>
            <div className="mt-1 font-mono text-zinc-500">
              Next.js · TypeScript · Tailwind
            </div>
          </div>
          <div className="rounded-lg border border-zinc-800/80 bg-zinc-950/60 p-3">
            <div className="font-medium text-zinc-200">Backend</div>
            <div className="mt-1 font-mono text-zinc-500">
              FastAPI · PostgreSQL · Redis
            </div>
          </div>
        </div>
      </div>
    </main>
  );
}
