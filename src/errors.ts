import { PayloadError } from "relay-runtime";

type PayloadFailure = Error & {
    source: { errors?: readonly PayloadError[] | null };
};

// Relay buries the server's messages in `source` when a mutation returns no data.
const isPayloadFailure = (error: Error): error is PayloadFailure =>
    "source" in error;

export const errorMessage = (error: Error): string => {
    const errors = isPayloadFailure(error) ? error.source.errors : null;
    return errors?.length
        ? errors.map((e) => e.message).join("; ")
        : error.message;
};
