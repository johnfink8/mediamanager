import React, { useState } from "react";
import { assessment, recommendation } from "./curation";
import { itemType } from "./types";
import { errorMessage } from "./errors";
import { itemLink } from "./util";
import { graphql, useMutation } from "react-relay";
import { AddItemMutation, DeleteItemMutation } from "./ItemList";
import { ItemListAddItemMutation } from "./__generated__/ItemListAddItemMutation.graphql";
import { ItemListDeleteItemMutation } from "./__generated__/ItemListDeleteItemMutation.graphql";
import { AIAttributeChipRetryAiMutation } from "./__generated__/AIAttributeChipRetryAiMutation.graphql";
import { RetryAIMutation } from "./AIAttributeChip";

const DeferItemMutation = graphql`
    mutation ItemDetailDeferItemMutation($input: DeferItemInput!) {
        deferItem(data: $input) {
            id @deleteRecord
        }
    }
`;

function getAttrValues(item: itemType, key: string): readonly string[] {
    return item.attributes?.find((a) => a.key === key)?.values ?? [];
}

function getAttrFirst(item: itemType, key: string): string | undefined {
    return getAttrValues(item, key)[0];
}

const VISIBLE_ATTR_SKIP = new Set([
    "ai",
    "size",
    "imdb",
    "category",
    "usenetdate",
    "tvdbid",
    "rageid",
]);

const Poster: React.FC<{ item: itemType }> = ({ item }) => {
    const title = item.checkedTitle || item.title || "";
    if (item.posterUrl) {
        return (
            <div className="poster">
                <div className="poster-img">
                    <img src={item.posterUrl} alt={title} />
                </div>
            </div>
        );
    }
    return (
        <div className="poster">
            <div className="poster-placeholder">
                <div className="poster-placeholder-inner">
                    <div className="label">No Poster</div>
                    <div className="title">{title}</div>
                    {item.type && (
                        <div className="meta">
                            {item.type === "tv" ? "TV" : "Movie"}
                        </div>
                    )}
                </div>
            </div>
        </div>
    );
};

const AIBlock: React.FC<{
    item: itemType;
    onRetry: () => void;
    isRetrying: boolean;
}> = ({ item, onRetry, isRetrying }) => {
    const ai = assessment(item);
    const link = itemLink(item);
    if (!ai) return null;
    const failed = ai.failed;
    const screened = ai.screened_out === true;
    const memo = ai.reason;
    const note = ai.editorial;
    const initial = ai.initial;
    const synopsisFailure = ai.synopsis_failure;
    return (
        <div className="ai-prominent">
            <div className="ai-text-label">{recommendation(ai)}</div>
            {screened && (
                <div className="ai-reason">
                    “Accept all recommended” will ignore this. Request a review
                    to get the curator’s take.
                </div>
            )}
            {note && <div className="ai-reason">{note}</div>}
            {!!ai.annotation_id && !note && !failed && (
                <div className="ai-reason">
                    {ai.editor_failed
                        ? "Curator note unavailable"
                        : ai.editor_retry_at
                        ? "Curator note delayed"
                        : "Writing curator note…"}
                </div>
            )}
            {memo &&
                (failed || !ai.annotation_id ? (
                    <div className="ai-reason">{memo}</div>
                ) : (
                    <details className="curator-evidence">
                        <summary>Why this recommendation?</summary>
                        <p>{memo}</p>
                        {typeof initial?.reason === "string" && (
                            <p>First impression — {initial.reason}</p>
                        )}
                    </details>
                ))}
            {synopsisFailure && (
                <div className="ai-reason">
                    Synopsis unavailable —{" "}
                    {String(synopsisFailure.message ?? "generation failed")}
                </div>
            )}
            <div className="curator-actions">
                {(failed || screened) && (
                    <button
                        className="ai-retry-btn"
                        onClick={onRetry}
                        disabled={isRetrying}
                    >
                        {isRetrying
                            ? "Reviewing…"
                            : screened
                            ? "Ask the curator"
                            : "Retry AI"}
                    </button>
                )}
                {link && (
                    <a href={link} target="_blank" rel="noreferrer">
                        Details ↗
                    </a>
                )}
            </div>
        </div>
    );
};

const CardTabs: React.FC<{ item: itemType }> = ({ item }) => {
    const [tab, setTab] = useState("overview");

    const genres = getAttrValues(item, "genres");
    const language = getAttrFirst(item, "originalLanguage");
    const status = getAttrFirst(item, "status");
    const network = getAttrFirst(item, "network");
    const size = getAttrFirst(item, "size");

    const visibleAttrs = (item.attributes ?? []).filter(
        (a) => !VISIBLE_ATTR_SKIP.has(a.key)
    );

    return (
        <div className="card-tabs">
            <div className="tabs-head">
                {["overview", "details"].map((t) => (
                    <button
                        key={t}
                        className={tab === t ? "on" : ""}
                        onClick={() => setTab(t)}
                    >
                        {t}
                    </button>
                ))}
                {size && (
                    <button
                        className={tab === "file" ? "on" : ""}
                        onClick={() => setTab("file")}
                    >
                        file
                    </button>
                )}
            </div>
            <div className="tab-body">
                {tab === "overview" && (
                    <div>
                        {genres.length > 0 && (
                            <div
                                className="genres"
                                style={{ marginBottom: 10 }}
                            >
                                {genres.map((g) => (
                                    <span key={g} className="genre-chip">
                                        {g}
                                    </span>
                                ))}
                            </div>
                        )}
                        {(language || status || network) && (
                            <dl className="kvgrid" style={{ marginTop: 8 }}>
                                {language && (
                                    <>
                                        <dt>Language</dt>
                                        <dd>{language}</dd>
                                    </>
                                )}
                                {status && (
                                    <>
                                        <dt>Status</dt>
                                        <dd>{status}</dd>
                                    </>
                                )}
                                {network && (
                                    <>
                                        <dt>Network</dt>
                                        <dd>{network}</dd>
                                    </>
                                )}
                            </dl>
                        )}
                        {genres.length === 0 &&
                            !language &&
                            !status &&
                            !network && (
                                <span style={{ color: "var(--fg-mute)" }}>
                                    No overview info available.
                                </span>
                            )}
                    </div>
                )}
                {tab === "details" && (
                    <dl className="kvgrid">
                        <dt>Type</dt>
                        <dd>{item.type === "tv" ? "TV" : "Movie"}</dd>
                        {visibleAttrs.map((attr) =>
                            attr.values.map((v, idx) => (
                                <React.Fragment key={`${attr.key}-${idx}`}>
                                    <dt>{attr.key}</dt>
                                    <dd>{v}</dd>
                                </React.Fragment>
                            ))
                        )}
                        {visibleAttrs.length === 0 && (
                            <>
                                <dt>—</dt>
                                <dd style={{ color: "var(--fg-mute)" }}>
                                    No details available
                                </dd>
                            </>
                        )}
                    </dl>
                )}
                {tab === "file" && (
                    <div>
                        {size && (
                            <div className="file-meta">
                                <span>
                                    <b>Size</b> {size}
                                </span>
                            </div>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
};

const ItemDetail: React.FC<{ item: itemType }> = ({ item }) => {
    const [exiting, setExiting] = useState<
        null | "added" | "ignored" | "deferred"
    >(null);
    const [addError, setAddError] = useState<string | null>(null);
    const [addItem] = useMutation<ItemListAddItemMutation>(AddItemMutation);
    const [deleteItem] =
        useMutation<ItemListDeleteItemMutation>(DeleteItemMutation);
    const [deferItem] = useMutation(DeferItemMutation);
    const [retryAi, isRetrying] =
        useMutation<AIAttributeChipRetryAiMutation>(RetryAIMutation);

    const title = item.checkedTitle || item.title || "";
    const size = getAttrFirst(item, "size");

    const handleAdd = () => {
        setAddError(null);
        setExiting("added");
        setTimeout(
            () =>
                addItem({
                    variables: { input: { id: item.id } },
                    onError: (error) => {
                        setExiting(null);
                        setAddError(errorMessage(error));
                    },
                }),
            500
        );
    };
    const handleDelete = () => {
        setExiting("ignored");
        setTimeout(
            () => deleteItem({ variables: { input: { id: item.id } } }),
            420
        );
    };
    const handleDefer = () => {
        setExiting("deferred");
        setTimeout(
            () => deferItem({ variables: { input: { id: item.id } } }),
            420
        );
    };
    const handleRetryAi = () => {
        retryAi({ variables: { input: { id: item.id } } });
    };

    return (
        <article
            className={`card${exiting ? " is-leaving" : ""}${
                exiting === "added" ? " is-accepting" : ""
            }`}
        >
            <Poster item={item} />
            <div className="card-body">
                <div className="card-head">
                    <div style={{ flex: 1, minWidth: 0 }}>
                        <h2>{title}</h2>
                    </div>
                    {item.added && (
                        <div className="added-pill">{item.added}</div>
                    )}
                </div>

                <AIBlock
                    item={item}
                    onRetry={handleRetryAi}
                    isRetrying={isRetrying}
                />

                <CardTabs item={item} />

                {addError && (
                    <div
                        role="alert"
                        style={{ color: "var(--bad)", fontSize: 13 }}
                    >
                        Couldn&apos;t add: {addError}
                    </div>
                )}

                <div className="card-actions">
                    <button className="btn-add" onClick={handleAdd}>
                        + Add
                    </button>
                    <button className="btn-action" onClick={handleDefer}>
                        Defer
                    </button>
                    <button
                        className="btn-action danger"
                        onClick={handleDelete}
                    >
                        Ignore
                    </button>
                    <span className="spacer" />
                    {size && (
                        <span
                            style={{
                                color: "var(--fg-mute)",
                                fontSize: 11,
                                fontFamily: "JetBrains Mono, monospace",
                            }}
                        >
                            {size}
                        </span>
                    )}
                </div>
            </div>
        </article>
    );
};

export default React.memo(ItemDetail);
