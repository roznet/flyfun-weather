import FlyFunCommon
import Foundation
import Testing
@testable import flyfun_weather

/// Sign-out clears the token store before the unregister request goes out, so the
/// request carries its own login and must leave the store alone whatever comes back.
@Suite(.serialized)
struct DeviceUnregisterTests {
    private func makeClient(store: InMemoryBearerTokenStore) -> APIClient {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [UnregisterStubProtocol.self]
        let session = URLSession(configuration: config)
        return APIClient(
            baseURL: URL(string: "https://unregister.test")!,
            tokenStore: store,
            rollingSession: RollingBearerSession(store: store, session: session),
            session: session
        )
    }

    @Test func sendsTheCapturedLoginAndIgnoresARenewal() async throws {
        UnregisterStubProtocol.reset(status: 204, headers: [RollingBearerSession.renewedTokenHeader: "renewed"])
        let store = InMemoryBearerTokenStore()  // already signed out

        try await makeClient(store: store).unregisterDevice("abc123", bearer: "old-login")

        let sent = try #require(UnregisterStubProtocol.lastRequest)
        #expect(sent.httpMethod == "DELETE")
        #expect(sent.url?.path == "/api/devices/abc123")
        #expect(sent.value(forHTTPHeaderField: "Authorization") == "Bearer old-login")
        #expect(store.token == nil)
    }

    @Test func aRefusalKeepsALoginMadeSince() async {
        UnregisterStubProtocol.reset(status: 401, headers: [:])
        let store = InMemoryBearerTokenStore(initialToken: "new-login")

        await #expect(throws: APIError.self) {
            try await makeClient(store: store).unregisterDevice("abc123", bearer: "old-login")
        }
        #expect(store.token == "new-login")
    }
}

private final class UnregisterStubProtocol: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var status = 204
    nonisolated(unsafe) private static var headers: [String: String] = [:]
    nonisolated(unsafe) private static var request: URLRequest?

    static var lastRequest: URLRequest? { lock.withLock { request } }

    static func reset(status: Int, headers: [String: String]) {
        lock.withLock {
            self.status = status
            self.headers = headers
            request = nil
        }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let (status, headers) = Self.lock.withLock {
            Self.request = request
            return (Self.status, Self.headers)
        }
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: headers)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
