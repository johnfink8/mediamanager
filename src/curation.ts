import type { itemType } from "./types";

function record(value: unknown): value is Record<string, unknown> {
    return !!value && typeof value === "object" && !Array.isArray(value);
}

function text(value: unknown) {
    return typeof value === "string" ? value : null;
}

type Assessment = {
    verdict: string | null;
    value: boolean | null;
    initial: { reason: string | null } | null;
    synopsis_failure: { message: string | null } | null;
    screened_out: boolean;
    failed: boolean;
    annotation_id: string | null;
    editorial: string | null;
    editor_failed: boolean;
    reason: string | null;
    editor_retry_at: number | null;
};

export function assessment(item: itemType): Assessment | null {
    const ai: unknown = item.attributes?.find((a) => a.key === "ai")?.details;
    if (!record(ai)) return null;
    return {
        verdict: text(ai.verdict),
        value: typeof ai.value === "boolean" ? ai.value : null,
        initial: record(ai.initial)
            ? { reason: text(ai.initial.reason) }
            : null,
        synopsis_failure: record(ai.synopsis_failure)
            ? { message: text(ai.synopsis_failure.message) }
            : null,
        screened_out: ai.screened_out === true,
        failed: !!(ai.failed || ai.failure),
        annotation_id: text(ai.annotation_id),
        editorial: text(ai.editorial),
        editor_failed: ai.editor_failed === true,
        reason: text(ai.reason ?? ai.ai_reason),
        editor_retry_at:
            typeof ai.editor_retry_at === "number" ? ai.editor_retry_at : null,
    };
}

export function bulkEligible(item: itemType) {
    const ai = assessment(item);
    return !!ai && !ai.failed && (ai.screened_out || ai.value !== null);
}

export function recommendation(ai: Record<string, unknown>): string {
    if (ai.failed || ai.failure) return "Assessment unavailable";
    if (ai.screened_out) return "Outside the statistical shortlist";
    switch (ai.verdict) {
        case "add":
            return "I’d add this";
        case "lean_add":
            return "Worth a look";
        case "lean_skip":
            return "I’d probably pass";
        case "skip":
            return "Easy pass";
    }
    if (ai.value === true) return "Recommended";
    if (ai.value === false) return "Probably pass";
    return "Awaiting review";
}

export const sections = [
    "Recommended",
    "Explore",
    "Awaiting review",
    "Probably pass",
    "Unlikely",
] as const;
export function section(item: itemType): (typeof sections)[number] {
    const ai = assessment(item);
    if (ai?.screened_out) return "Unlikely";
    if (!ai || ai.failed) return "Awaiting review";
    if (ai.value === true) return ai.initial ? "Explore" : "Recommended";
    if (ai.value === false) return "Probably pass";
    return "Awaiting review";
}
