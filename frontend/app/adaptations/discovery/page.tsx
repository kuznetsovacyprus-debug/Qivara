"use client";
import { OpportunitiesTable } from "@/components/AdaptationBlocks";
import { Err } from "@/components/Shell";
import { useApi } from "@/lib/hooks";

// Factory queue "Drama-Driven Novel Discovery": works ranked by the Translation Priority Score.
export default function DramaDrivenDiscovery() {
  const { data, error } = useApi<any[]>("/api/v1/core/adaptations?tab=opportunities");
  return (
    <>
      <h1>Drama-Driven Novel Discovery</h1>
      <Err e={error} />
      <OpportunitiesTable rows={data} />
    </>
  );
}
