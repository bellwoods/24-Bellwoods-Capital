// The backend answers 429 {"response": "RateLimited", "retry_after": <seconds>} when there
// have been too many sign-in, sign-up or password reset attempts.
export function rateLimitMessage(retryAfterSeconds) {
    const minutes = Math.ceil(Number(retryAfterSeconds) / 60);
    const wait = Number.isFinite(minutes) && minutes > 0
        ? `${minutes} minute${minutes === 1 ? "" : "s"}`
        : "a few minutes";
    return `Too many attempts. Wait ${wait} and try again.`;
}
