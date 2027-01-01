// Covers how the app handles responses from the merged backend (team 7's login, logout,
// rate limits and contact matching, and its refusal to sell a quest twice).
import {Alert} from "react-native";
import {NetworkContextProvider} from "../contexts/Networking";
import {rateLimitMessage} from "../contexts/networkingHelpers/rateLimit";

jest.mock("../contexts/networkingHelpers/BackendURL", () => "http://backend.test");

const originalFetch = global.fetch;

// Lets us call the provider's methods without rendering it: setState just merges into this.state.
function makeProvider() {
    const provider = new NetworkContextProvider({});
    provider.setState = (update, callback) => {
        const changes = typeof update === "function" ? update(provider.state, provider.props) : update;
        provider.state = {...provider.state, ...changes};
    };
    return provider;
}

const reply = (status, body) => ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
});

beforeEach(() => {
    jest.spyOn(console, "log").mockImplementation(() => {});
    jest.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(() => {
    global.fetch = originalFetch;
    jest.restoreAllMocks();
});

describe("signIn", () => {
    it("signs in with one request and no separate activation check", async () => {
        const provider = makeProvider();
        provider.setToken = jest.fn();
        provider.checkIfAdmin = jest.fn();
        provider.getUserMeta = jest.fn();
        global.fetch = jest.fn().mockResolvedValue(reply(200, {token: "abc", username: "alice"}));

        expect(await provider.signIn("alice@example.com", "pw", {quiet: true})).toBe("ok");

        expect(global.fetch).toHaveBeenCalledTimes(1);
        const [calledUrl, request] = global.fetch.mock.calls[0];
        expect(calledUrl).toBe("http://backend.test/api/auth/login/");
        expect(JSON.parse(request.body)).toEqual({identifier: "alice@example.com", password: "pw"});
        expect(provider.state.username).toBe("alice");
    });

    it("says the account isn't activated when login reports it", async () => {
        const provider = makeProvider();
        provider.notActivatedAlert = jest.fn();
        provider.WrongPasswordAlert = jest.fn();
        global.fetch = jest.fn().mockResolvedValue(reply(400, {response: "NotActivated"}));

        expect(await provider.signIn("alice", "pw")).toBe("inactive");
        expect(provider.notActivatedAlert).toHaveBeenCalled();
        expect(provider.WrongPasswordAlert).not.toHaveBeenCalled();
    });

    it("explains a rate limit instead of saying the password is wrong", async () => {
        const provider = makeProvider();
        provider.WrongPasswordAlert = jest.fn();
        const alert = jest.spyOn(Alert, "alert").mockImplementation(() => {});
        global.fetch = jest.fn().mockResolvedValue(reply(429, {response: "RateLimited", retry_after: 900}));

        expect(await provider.signIn("alice", "pw")).toBe("wrong");
        expect(alert).toHaveBeenCalledWith("Login Unsuccessful", "Too many attempts. Wait 15 minutes and try again.",
            expect.any(Array));
        expect(provider.WrongPasswordAlert).not.toHaveBeenCalled();
    });
});

describe("signOut", () => {
    it("revokes the login token on the server after push tokens are cleaned up", async () => {
        const provider = makeProvider();
        provider.state = {...provider.state, token: "abc"};
        provider.removeToken = jest.fn();
        provider.stopPushTokenUpdates = jest.fn();
        const order = [];
        provider.cleanupPushTokens = jest.fn(async () => order.push("cleanup"));
        global.fetch = jest.fn(async (calledUrl) => {
            order.push(calledUrl);
            return reply(200, {response: "Logged out"});
        });

        await provider.signOut();
        await provider.pushCleanup;

        expect(order).toEqual(["cleanup", "http://backend.test/api/auth/logout/"]);
        expect(global.fetch.mock.calls[0][1].headers.Authorization).toBe("Token abc");
        expect(provider.state.isAuthenticated).toBe(false);
    });
});

describe("unlockQuest", () => {
    it("treats buying a quest you already own as bought", async () => {
        const provider = makeProvider();
        provider.getFeaturedQuests = jest.fn();
        provider.getCoins = jest.fn();
        provider.displayNoConnectionAlert = jest.fn();
        global.fetch = jest.fn().mockResolvedValue(reply(400, {response: "quest already unlocked"}));

        expect(await provider.unlockQuest(1)).toEqual({response: "quest already unlocked"});
        expect(provider.displayNoConnectionAlert).not.toHaveBeenCalled();
        expect(provider.getFeaturedQuests).toHaveBeenCalledWith(true);
        expect(provider.getCoins).toHaveBeenCalled();
    });
});

describe("numberIsConnected", () => {
    it("looks the number up through match-phone-numbers", async () => {
        const provider = makeProvider();
        global.fetch = jest.fn().mockResolvedValue(reply(200, {matches: {"4165551111": "bob"}}));

        expect(await provider.numberIsConnected("4165551111")).toEqual({linked: true, username: "bob"});
        const [calledUrl, request] = global.fetch.mock.calls[0];
        expect(calledUrl).toBe("http://backend.test/api/auth/match-phone-numbers/");
        expect(JSON.parse(request.body)).toEqual({phone_numbers: ["4165551111"]});
    });

    it("reports numbers without an account as not linked", async () => {
        const provider = makeProvider();
        global.fetch = jest.fn().mockResolvedValue(reply(200, {matches: {}}));
        expect(await provider.numberIsConnected("4165559999")).toEqual({linked: false, username: ""});
    });
});

describe("rateLimitMessage", () => {
    it("rounds the wait up to whole minutes", () => {
        expect(rateLimitMessage(60)).toBe("Too many attempts. Wait 1 minute and try again.");
        expect(rateLimitMessage(61)).toBe("Too many attempts. Wait 2 minutes and try again.");
        expect(rateLimitMessage(undefined)).toBe("Too many attempts. Wait a few minutes and try again.");
    });
});
