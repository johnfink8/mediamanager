import type { itemType } from "./types";

export function assessment(item: itemType) {
    return item.attributes?.find((a) => a.key === "ai")?.details as
        | Record<string, unknown>
        | null
        | undefined;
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
    if (ai.value === true || ai.value === "true") return "Recommended";
    if (ai.value === false || ai.value === "false") return "Probably pass";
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
    if (!ai || ai.failed || ai.failure) return "Awaiting review";
    if (ai.value === true || ai.value === "true")
        return ai.initial ? "Explore" : "Recommended";
    if (ai.value === false || ai.value === "false") return "Probably pass";
    return "Awaiting review";
}
