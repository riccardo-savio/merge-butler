"use client";

import { useState } from "react";
import useSWR from "swr";

import { Segmented } from "@/components/ui/segmented";
import { swrFetcher } from "@/lib/api";
import { driverOutcomeCounts } from "@/lib/jobs";
import type { Job } from "@/lib/types";

/** How many recent jobs are fetched and counted (the API's cap). */
const WINDOW = 200;

type DriverFilter = "all" | Job["driver"];

const OPTIONS: readonly { value: DriverFilter; label: string }[] = [
  { value: "all", label: "Tutti" },
  { value: "claude", label: "claude" },
  { value: "pi", label: "pi" },
];

/** Outcomes of the recent sessions, optionally for one driver, to compare claude and pi. */
export function DriverOutcomes() {
  const [driver, setDriver] = useState<DriverFilter>("all");
  const query = driver === "all" ? "" : `&driver=${driver}`;
  const { data } = useSWR<Job[]>(`/api/jobs?limit=${WINDOW}${query}`, swrFetcher, { refreshInterval: 15_000 });
  const counts = driverOutcomeCounts(data ?? []);
  const window = Math.min(data?.length ?? WINDOW, WINDOW);
  return (
    <section aria-labelledby="driver-outcomes" className="rounded-xl border bg-card px-4 py-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h2 id="driver-outcomes" className="text-[13px] font-semibold">
          Esiti per driver{" "}
          <span className="font-normal text-muted-foreground">ultimi {window} job</span>
        </h2>
        <Segmented label="Filtra per driver" value={driver} options={OPTIONS} onChange={setDriver} />
      </div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-[13px] sm:grid-cols-4">
        {counts.map(({ label, count }) => (
          <div key={label} className="flex items-baseline justify-between gap-2">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="font-medium">{count}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
