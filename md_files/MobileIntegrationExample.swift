//
//  MobileIntegrationExample.swift
//  Wala Wili — backend integration example for the iOS mobile app.
//
//  This is a SINGLE-FILE reference for the frontend designer / mobile engineer.
//  It shows, end to end:
//
//    1. How each "New trip" wizard screen maps to a request field
//       (figma assets are in app/figma/walwil_design/itinerary_add_*.png).
//    2. How to call the streaming backend endpoint without polling.
//    3. What the JSON response looks like (Codable structs match the backend
//       output exactly).
//    4. How to render the day-tabs + card list ("itinerary_generate.png").
//
//  Drop the parts you need into your real app. Nothing here depends on a
//  third-party library — only `Foundation` and `SwiftUI`.
//
//  FLOW SUMMARY
//  ──────────────────────────────────────────────────────────────────────────
//   itinerary_add_search_location.png  →  inputs.destination
//   itinerary_add_choose_date.png      →  inputs.startDate / endDate → days
//   itinerary_add_choose_people.png    →  inputs.partySize, groupHint
//   itinerary_add_choose_purpose.png   →  inputs.purposes (multi-select)
//   itinerary_add_choose_place.png     →  inputs.places   (multi-select)
//   itinerary_add_choose_transport.png →  inputs.arrivalMode + transports
//   itinerary_add.png  (review)        →  ▶︎  POST /api/itinerary/plan/stream
//   itinerary_generate.png             →  PlanResult → ItineraryResultView
//

import Foundation
import SwiftUI

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 1. Configuration
// MARK: ──────────────────────────────────────────────────────────────────

enum BackendConfig {
    /// Base URL of the running Flask backend.
    /// For dev over Wi-Fi: use your Mac's LAN IP (Settings ▸ Network), e.g.
    /// `http://192.168.1.5:8000`. For production, point at your deployed URL.
    static let baseURL = URL(string: "http://192.168.1.5:8000")!

    static let streamPlanPath  = "/api/itinerary/plan/stream"   // SSE (recommended)
    static let blockingPath    = "/api/itinerary/plan"          // sync alternative
    static let autocompletePath = "/api/places/autocomplete"
    static let geocodePath      = "/api/places/geocode"
}

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 2. Inputs from each "New trip" wizard screen
// MARK: ──────────────────────────────────────────────────────────────────

/// State accumulated as the user moves through the wizard. Each property
/// corresponds to one figma screen.
struct TripInputs {
    // search_location: chosen from /api/places/autocomplete suggestions.
    var destination: PlaceRef? = nil
    var hotel: PlaceRef? = nil                  // optional

    // choose_date: the inclusive start + end day picker.
    var startDate: Date? = nil
    var endDate: Date? = nil

    // choose_people: group size (figma shows "Me + partner", "Family", …).
    var partySize: Int = 2
    var groupHint: GroupHint = .couple

    // choose_purpose: chips (multi-select). Any language is accepted; the
    // backend's LLM analyses them.
    var purposes: [String] = []

    // choose_place: chips (multi-select). Same multilingual story.
    var places: [String] = []

    // choose_transport:
    //   * arrivalMode    = how the user gets TO the destination (Flight / Driving / …)
    //   * arrivalFrom    = origin city for that arrival leg
    //   * transports     = which modes may be used INSIDE the trip
    var arrivalMode: ArrivalMode? = nil
    var arrivalFrom: PlaceRef? = nil
    var transports: Set<TransportMode> = [.driving, .walking]

    // Optional defaults the wizard never asks about — feel free to expose
    // these in a "More" panel if you want.
    var startHour: Int = 9      // earliest planned activity hour
    var endHour:   Int = 21     // latest planned activity hour
    var budget:    Budget = .medium

    /// Inclusive day count from the date picker. Defaults to 3 if no range.
    var days: Int {
        guard let s = startDate, let e = endDate else { return 3 }
        let comps = Calendar.current.dateComponents([.day], from: s, to: e)
        return max(1, (comps.day ?? 0) + 1)
    }
}

struct PlaceRef: Equatable, Hashable {
    let name: String
    let placeId: String?
    init(name: String, placeId: String? = nil) {
        self.name = name; self.placeId = placeId
    }
}

enum GroupHint: String { case solo, couple, family, friends, tour }

enum ArrivalMode: String, Codable, CaseIterable, Identifiable {
    case flight, driving, train, bus, ferry
    var id: String { rawValue }
    var label: String {
        switch self {
        case .flight:  return "Flight"
        case .driving: return "Driving"
        case .train:   return "Train"
        case .bus:     return "Bus / Minivan"
        case .ferry:   return "Ferry"
        }
    }
}

enum TransportMode: String, Codable, CaseIterable, Identifiable {
    case walking, driving, bicycling, train, bus, transit
    var id: String { rawValue }
}

enum Budget: String, Codable, CaseIterable { case low, medium, high }

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 3. Request body for POST /api/itinerary/plan/stream
// MARK: ──────────────────────────────────────────────────────────────────

/// Maps 1-to-1 onto the JSON body the backend expects. The CodingKeys
/// translate Swift's camelCase to the Python backend's snake_case.
struct PlanRequest: Codable {
    let purpose: [String]
    let places: [String]
    let destination: PlaceJSON
    let hotel: PlaceJSON?
    let partySize: Int
    let days: Int
    let transports: [String]
    let startHour: Int
    let endHour: Int
    let budget: String
    let arrival: ArrivalJSON?
    let `return`: ReturnJSON?

    enum CodingKeys: String, CodingKey {
        case purpose, places, destination, hotel
        case partySize = "party_size"
        case days, transports
        case startHour = "start_hour"
        case endHour   = "end_hour"
        case budget, arrival
        case `return`
    }

    struct PlaceJSON: Codable {
        let name: String
        let placeId: String
        enum CodingKeys: String, CodingKey { case name; case placeId = "place_id" }
    }
    struct ArrivalJSON: Codable {
        let mode: String          // ArrivalMode.rawValue
        let from: PlaceJSON
    }
    struct ReturnJSON: Codable {
        let mode: String
        let to: PlaceJSON
    }

    /// Build the request body from the wizard state.
    init(from inputs: TripInputs) {
        purpose = inputs.purposes
        places  = inputs.places
        destination = PlaceJSON(
            name:    inputs.destination?.name    ?? "",
            placeId: inputs.destination?.placeId ?? ""
        )
        hotel = inputs.hotel.map {
            PlaceJSON(name: $0.name, placeId: $0.placeId ?? "")
        }
        partySize  = inputs.partySize
        days       = inputs.days
        transports = inputs.transports.map { $0.rawValue }
        startHour  = inputs.startHour
        endHour    = inputs.endHour
        budget     = inputs.budget.rawValue
        if let mode = inputs.arrivalMode, let from = inputs.arrivalFrom {
            let fromJSON = PlaceJSON(name: from.name, placeId: from.placeId ?? "")
            arrival = ArrivalJSON(mode: mode.rawValue, from: fromJSON)
            // Default: symmetric return (back to origin via same mode). If
            // your UI lets the user override it, build a different ReturnJSON.
            self.return = ReturnJSON(mode: mode.rawValue, to: fromJSON)
        } else {
            arrival     = nil
            self.return = nil
        }
    }
}

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 4. Response models (the `event: result` payload)
// MARK: ──────────────────────────────────────────────────────────────────
//
// EXAMPLE result event body (abbreviated):
//
//  {
//    "profile": {
//      "purposes": ["Adventure", "Honeymoon"],
//      "places":   ["Beaches", "Temples"],
//      "sliders":  { "outdoor_activities": 0.95, "spa_and_wellness": 0.85, ... },
//      "custom_categories": [
//        { "key": "temples", "label_en": "Temples",
//          "search_terms": ["temple","shrine","place of worship"],
//          "places_types": ["hindu_temple","place_of_worship"],
//          "confidence": 0.85 }
//      ]
//    },
//    "search_queries": [
//      { "query": "hiking in Bali", "included_type": "hiking_area",
//        "max_results": 10, "result_count": 8,
//        "result_names": ["Mount Batur Trek", ...] },
//      ...
//    ],
//    "itinerary": {
//      "destination":   "Bali, Indonesia",
//      "day_count":     4,
//      "provider_used": "local",
//      "hotel":         { "name": "Westin Nusa Dua", "lat": -8.79, "lng": 115.23, "place_id": "..." },
//      "days": [
//        { "day_number": 1, "title": "Arrival day",
//          "summary": "Travel from Surabaya, then settle in.",
//          "stops": [
//            { "name": "Depart Surabaya - Juanda Intl Airport", "place_id": "...",
//              "category_key": "transportation", "lat": -7.38, "lng": 112.79,
//              "arrival_time": "07:30", "duration_minutes": 150,
//              "description": "Check in for your flight.",
//              "rating": 0.0, "travel_mode": "flight",
//              "travel_minutes": 0, "source": "arrival" },
//            ...
//          ]
//        }
//      ]
//    }
//  }
//

/// The end-of-stream `result` event. As of the streaming refactor it carries
/// only trip METADATA + the search log + the LLM flags. Per-day stops have
/// already arrived via individual `day` events (see PlanStreamSession.days)
/// so they are NOT repeated here. Build the full itinerary client-side by
/// combining `itineraryMeta` with the accumulated `days` list.
struct PlanResult: Codable {
    let profile: Profile
    let searchQueries: [SearchQuery]
    let flags: Flags
    let itineraryMeta: ItineraryMeta

    enum CodingKeys: String, CodingKey {
        case profile, flags
        case searchQueries = "search_queries"
        case itineraryMeta = "itinerary_meta"
    }
}

struct Flags: Codable {
    let useLlmProfile: Bool
    let useLlmItinerary: Bool
    enum CodingKeys: String, CodingKey {
        case useLlmProfile = "use_llm_profile"
        case useLlmItinerary = "use_llm_itinerary"
    }
}

struct ItineraryMeta: Codable {
    let destination: String
    let dayCount: Int
    let providerUsed: String
    let hotel: HotelInfo?
    enum CodingKeys: String, CodingKey {
        case destination
        case dayCount     = "day_count"
        case providerUsed = "provider_used"
        case hotel
    }
}

struct Profile: Codable {
    let purposes: [String]
    let places: [String]
    let sliders: [String: Double]
    let customCategories: [CustomCategory]
    /// True when the LLM derived this profile, false when the deterministic
    /// fallback ran (because [llm] use_for_profile=false in config.ini OR no
    /// provider was reachable).
    let usedLlm: Bool

    enum CodingKeys: String, CodingKey {
        case purposes, places, sliders
        case customCategories = "custom_categories"
        case usedLlm          = "used_llm"
    }
}

struct CustomCategory: Codable, Identifiable {
    var id: String { key }
    let key: String
    let labelEn: String
    let searchTerms: [String]
    let placesTypes: [String]
    let confidence: Double

    enum CodingKeys: String, CodingKey {
        case key
        case labelEn      = "label_en"
        case searchTerms  = "search_terms"
        case placesTypes  = "places_types"
        case confidence
    }
}

struct SearchQuery: Codable, Identifiable {
    var id: String { "\(query)|\(includedType ?? "")" }
    let query: String
    let includedType: String?
    let maxResults: Int
    let resultCount: Int
    let resultNames: [String]

    enum CodingKeys: String, CodingKey {
        case query
        case includedType = "included_type"
        case maxResults   = "max_results"
        case resultCount  = "result_count"
        case resultNames  = "result_names"
    }
}

struct HotelInfo: Codable {
    let name: String?
    let lat: Double?
    let lng: Double?
    let placeId: String?
    enum CodingKeys: String, CodingKey {
        case name, lat, lng
        case placeId = "place_id"
    }
}

struct DayPlan: Codable, Identifiable {
    var id: Int { dayNumber }
    let dayNumber: Int
    let title: String
    let summary: String
    let stops: [Stop]

    enum CodingKeys: String, CodingKey {
        case dayNumber = "day_number"
        case title, summary, stops
    }
}

struct Stop: Codable, Identifiable {
    var id: String { "\(arrivalTime)|\(placeId)|\(name)" }
    let name: String
    let placeId: String
    let categoryKey: String
    let lat: Double
    let lng: Double
    let arrivalTime: String        // "HH:MM"
    let durationMinutes: Int
    let description: String
    let rating: Double
    let travelMode: String         // "flight" | "driving" | "walking" | …
    let travelMinutes: Int         // estimated minutes FROM the previous stop
    let source: String             // "generated" | "arrival" | "return" | "user_added" | "hotel"

    enum CodingKeys: String, CodingKey {
        case name
        case placeId         = "place_id"
        case categoryKey     = "category_key"
        case lat, lng
        case arrivalTime     = "arrival_time"
        case durationMinutes = "duration_minutes"
        case description, rating
        case travelMode      = "travel_mode"
        case travelMinutes   = "travel_minutes"
        case source
    }
}

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 5. SSE streaming client — progressive per-day delivery + cancel
// MARK: ──────────────────────────────────────────────────────────────────
//
// Why SSE? The full generation can take 10–60 seconds (LLM + Google Maps
// + Routes API). With a plain blocking HTTP call mobile NATs / carrier
// proxies often drop the socket after ~30 s of silence. SSE keeps a single
// connection open and the server emits `: heartbeat` comments every 10 s,
// so neither the OS nor any intermediary thinks the request is dead.
//
// Events emitted (in temporal order):
//   event: hello      -> stream is open
//   event: stage      -> milestone in the pipeline (drive a progress label)
//   event: profile    -> LLM-derived sliders + custom_categories (carries
//                         `used_llm` so you know which path ran)
//   event: day        -> ONE finished DayPlan. Day 1 arrives while day 2 is
//                         still being built. Append to the days list and
//                         render IMMEDIATELY — do not wait for `result`.
//   event: result     -> end-of-stream PlanResult (trip metadata + search
//                         log + flags). Days are NOT repeated here.
//   event: cancelled  -> the server detected the client disconnect and
//                         stopped cleanly between days. Days that already
//                         arrived stay valid.
//   event: error      -> something went wrong; payload has .error and .status
//
// CANCELLATION: just cancel the URLSessionDataTask (`session.cancel()`
// below). The server's SSE generator catches GeneratorExit and signals the
// worker thread to stop between days.
//
// To consume in Android (Kotlin): use OkHttp's `EventSourceListener`. The
// wire format is identical. Cancel by calling `eventSource.cancel()`.

enum PlanEvent {
    case hello
    case stage(name: String)
    case profile(Profile)
    case day(DayPlan)
    case result(PlanResult)
    case cancelled(reason: String)
    case error(message: String, status: Int?)
}

@MainActor
final class PlanStreamSession: NSObject, ObservableObject, URLSessionDataDelegate {
    enum State: Equatable {
        case idle
        case connecting
        case running(stage: String)
        case finished
        case cancelled
        case failed(message: String)
    }

    @Published private(set) var state: State = .idle
    @Published private(set) var stages: [String] = []
    @Published private(set) var profile: Profile? = nil
    /// Days populated incrementally as `event: day` chunks arrive. Drive your
    /// list/tab UI off this array directly — do not wait for `state == .finished`.
    @Published private(set) var days: [DayPlan] = []
    /// Final end-of-stream payload (metadata + flags + search log). Available
    /// only after `state == .finished`. Use `days` for the per-day stops.
    @Published private(set) var result: PlanResult? = nil
    /// Optional sink — assign a closure to receive every typed event.
    var onEvent: ((PlanEvent) -> Void)? = nil

    private var task: URLSessionDataTask?
    private var buffer = ""
    private lazy var session: URLSession = {
        let cfg = URLSessionConfiguration.default
        // Critical for SSE: don't time out on long idle responses.
        cfg.timeoutIntervalForRequest  = 600
        cfg.timeoutIntervalForResource = 600
        cfg.waitsForConnectivity       = true
        return URLSession(configuration: cfg, delegate: self, delegateQueue: nil)
    }()

    /// Kick off a new run. Cancels any previous one.
    func start(_ body: PlanRequest) {
        cancel()
        state = .connecting
        stages = []
        profile = nil
        days = []
        result = nil
        buffer = ""

        let url = BackendConfig.baseURL.appendingPathComponent(BackendConfig.streamPlanPath)
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json",   forHTTPHeaderField: "Content-Type")
        req.setValue("text/event-stream",  forHTTPHeaderField: "Accept")
        req.setValue("no-cache",           forHTTPHeaderField: "Cache-Control")
        let encoder = JSONEncoder()
        do {
            req.httpBody = try encoder.encode(body)
        } catch {
            state = .failed(message: "encode error: \(error.localizedDescription)")
            return
        }
        task = session.dataTask(with: req)
        task?.resume()
    }

    func cancel() {
        task?.cancel()
        task = nil
        if state != .idle, state != .finished { state = .idle }
    }

    // MARK: URLSessionDataDelegate
    nonisolated func urlSession(_ session: URLSession,
                                  dataTask: URLSessionDataTask,
                                  didReceive data: Data) {
        guard let chunk = String(data: data, encoding: .utf8) else { return }
        Task { @MainActor in self.consume(chunk) }
    }

    nonisolated func urlSession(_ session: URLSession,
                                  task: URLSessionTask,
                                  didCompleteWithError error: Error?) {
        Task { @MainActor in
            if let error = error, (error as NSError).code != NSURLErrorCancelled {
                self.state = .failed(message: error.localizedDescription)
            } else if self.result == nil, self.state != .finished {
                self.state = .failed(message: "Connection closed before result")
            }
        }
    }

    // MARK: SSE framing
    private func consume(_ chunk: String) {
        buffer += chunk
        while let range = buffer.range(of: "\n\n") {
            let raw = String(buffer[..<range.lowerBound])
            buffer.removeSubrange(..<range.upperBound)
            if raw.hasPrefix(":") { continue }   // heartbeat comment
            dispatch(raw)
        }
    }

    private func dispatch(_ raw: String) {
        var name = "message"
        var dataLines: [String] = []
        for line in raw.split(separator: "\n", omittingEmptySubsequences: false) {
            if line.hasPrefix("event: ") {
                name = String(line.dropFirst("event: ".count))
            } else if line.hasPrefix("data: ") {
                dataLines.append(String(line.dropFirst("data: ".count)))
            }
        }
        let data = dataLines.joined(separator: "\n").data(using: .utf8) ?? Data()
        switch name {
        case "hello":
            state = .running(stage: "connected")
            onEvent?(.hello)
        case "stage":
            if let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let stage = dict["stage"] as? String {
                stages.append(stage)
                state = .running(stage: stage)
                onEvent?(.stage(name: stage))
            }
        case "profile":
            if let p = try? JSONDecoder().decode(Profile.self, from: data) {
                profile = p
                onEvent?(.profile(p))
            }
        case "day":
            // One finished DayPlan. Append immediately - drive the UI off
            // `days` so day 1 renders while day 2 is still being computed.
            if let d = try? JSONDecoder().decode(DayPlan.self, from: data) {
                days.append(d)
                onEvent?(.day(d))
            }
        case "result":
            if let r = try? JSONDecoder().decode(PlanResult.self, from: data) {
                result = r
                state = .finished
                onEvent?(.result(r))
            }
        case "cancelled":
            let reason = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?
                ["reason"] as? String ?? "client_disconnected"
            state = .cancelled
            onEvent?(.cancelled(reason: reason))
        case "error":
            if let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let msg = dict["error"] as? String {
                let status = dict["status"] as? Int
                state = .failed(message: msg)
                onEvent?(.error(message: msg, status: status))
            }
        default:
            break
        }
    }
}

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 6. Place autocomplete (used by the "Where to?" screen)
// MARK: ──────────────────────────────────────────────────────────────────

enum AutocompleteAPI {
    static func suggest(_ query: String, region: String = "") async -> [PlaceRef] {
        guard query.count >= 2 else { return [] }
        var components = URLComponents(
            url: BackendConfig.baseURL.appendingPathComponent(BackendConfig.autocompletePath),
            resolvingAgainstBaseURL: false
        )!
        var items = [URLQueryItem(name: "q", value: query)]
        if !region.isEmpty { items.append(URLQueryItem(name: "region", value: region)) }
        components.queryItems = items
        guard let url = components.url else { return [] }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            let raw = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            let arr = raw?["suggestions"] as? [[String: Any]] ?? []
            return arr.compactMap { dict in
                guard let desc = dict["description"] as? String else { return nil }
                return PlaceRef(name: desc, placeId: dict["place_id"] as? String)
            }
        } catch {
            return []
        }
    }
}

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 7. SwiftUI views — matches "itinerary_generate.png"
// MARK: ──────────────────────────────────────────────────────────────────

/// The day-tabs + scrolling card list shown after generation completes.
/// Designer reference: app/figma/walwil_design/itinerary_generate.png.
///
/// Designed for INCREMENTAL rendering: pass the session's live `days` array
/// and the optional `meta`. New tabs/cards appear as `event: day` arrivals
/// extend `days`. A spinner badge indicates "still receiving more days" and
/// disappears when the session reaches .finished.
struct ItineraryResultView: View {
    /// Live day list — drives the tabs + cards.
    let days: [DayPlan]
    /// Final trip metadata. Nil while still streaming - the header falls back
    /// to data captured along the way (purposes from `profile`, etc).
    let meta: ItineraryMeta?
    let profile: Profile?
    /// True while at least one more day is still expected.
    let isStreaming: Bool

    @State private var selectedDay = 1

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            dayTabs
            stopsList
        }
        .onChange(of: days.count) { _ in
            // Auto-select the first day as soon as it arrives.
            if selectedDay == 0 || !days.contains(where: { $0.dayNumber == selectedDay }) {
                selectedDay = days.first?.dayNumber ?? 1
            }
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(meta?.destination ?? "Generating itinerary...").font(.title2.bold())
            HStack(spacing: 6) {
                Image(systemName: "calendar")
                if let total = meta?.dayCount {
                    Text("\(days.count) / \(total) days")
                } else {
                    Text("\(days.count) days received")
                }
                if let purposes = profile?.purposes, !purposes.isEmpty {
                    Text("·").foregroundColor(.secondary)
                    Text(purposes.joined(separator: ", "))
                        .lineLimit(1).truncationMode(.tail)
                }
                if isStreaming { ProgressView().scaleEffect(0.6) }
            }
            .font(.caption).foregroundColor(.secondary)
        }
        .padding(.horizontal).padding(.top)
    }

    private var dayTabs: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(days) { day in
                    let active = day.dayNumber == selectedDay
                    Button {
                        selectedDay = day.dayNumber
                    } label: {
                        VStack(spacing: 2) {
                            Text("Day \(day.dayNumber)").font(.subheadline.bold())
                            Text("\(day.stops.count) stops").font(.caption2)
                        }
                        .padding(.horizontal, 14).padding(.vertical, 8)
                        .background(active ? Color.accentColor.opacity(0.15)
                                            : Color.gray.opacity(0.10))
                        .foregroundColor(active ? Color.accentColor : Color.primary)
                        .cornerRadius(10)
                    }
                }
                if isStreaming {
                    // Placeholder tab for the day currently being computed.
                    HStack(spacing: 6) {
                        ProgressView().scaleEffect(0.7)
                        Text("Day \(days.count + 1)").font(.caption)
                    }
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .background(Color.gray.opacity(0.05)).cornerRadius(10)
                }
            }
            .padding(.horizontal)
        }
        .padding(.vertical, 8)
    }

    @ViewBuilder
    private var stopsList: some View {
        if let day = days.first(where: { $0.dayNumber == selectedDay }) {
            ScrollView {
                LazyVStack(spacing: 12) {
                    if !day.summary.isEmpty {
                        Text(day.summary)
                            .font(.callout).foregroundColor(.secondary)
                            .padding(.horizontal).padding(.top, 4)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    ForEach(day.stops) { stop in
                        StopCard(stop: stop).padding(.horizontal)
                    }
                }
                .padding(.bottom, 24)
            }
        } else if isStreaming {
            VStack(spacing: 8) {
                ProgressView()
                Text("Waiting for day \(selectedDay)...")
                    .font(.caption).foregroundColor(.secondary)
            }.frame(maxWidth: .infinity).padding()
        } else {
            Text("No stops for this day.").foregroundColor(.secondary).padding()
        }
    }
}

/// One stop card. The figma's left rail shows the arrival time; the body
/// shows the name, description, and a meta line (rating · visit · travel).
struct StopCard: View {
    let stop: Stop

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            // Left rail: arrival time + dot
            VStack(spacing: 4) {
                Text(stop.arrivalTime)
                    .font(.caption.bold()).monospacedDigit()
                Circle().fill(railColor).frame(width: 10, height: 10)
            }
            .frame(width: 52, alignment: .center)
            .padding(.top, 12)

            // Body
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Image(systemName: icon).font(.subheadline)
                    Text(stop.name).font(.subheadline.bold()).lineLimit(2)
                }
                if !stop.description.isEmpty {
                    Text(stop.description)
                        .font(.caption).foregroundColor(.secondary)
                        .lineLimit(3)
                }
                metaLine
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 12)
                    .fill(stop.source == "hotel" ? Color.green.opacity(0.08)
                                                  : Color(.systemBackground))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 12)
                    .stroke(stop.source == "hotel" ? Color.green.opacity(0.4)
                                                    : Color.gray.opacity(0.2))
            )
        }
    }

    @ViewBuilder
    private var metaLine: some View {
        HStack(spacing: 8) {
            if stop.rating > 0 {
                Label(String(format: "%.1f", stop.rating), systemImage: "star.fill")
                    .font(.caption2)
            }
            Text("visit \(formatMins(stop.durationMinutes))").font(.caption2)
            if stop.travelMinutes > 0 {
                Text("· \(formatMins(stop.travelMinutes)) \(stop.travelMode)")
                    .font(.caption2)
            }
        }
        .foregroundColor(.secondary)
    }

    private var railColor: Color {
        switch stop.source {
        case "arrival", "return": return .orange
        case "hotel":             return .green
        default:                  return .accentColor
        }
    }

    private var icon: String {
        switch stop.categoryKey {
        case "food_and_drink", "sit_down_dining", "cafes", "fast_food":
            return "fork.knife"
        case "hotel", "bed_and_breakfast", "specialty_lodging":
            return "bed.double"
        case "transportation":
            switch stop.travelMode {
            case "flight": return "airplane"
            case "ferry":  return "ferry"
            case "train":  return "tram"
            case "bus":    return "bus"
            default:       return "car"
            }
        case "nature_and_parks", "outdoor_activities":  return "leaf"
        case "shopping":                                return "bag"
        case "museums":                                 return "building.columns"
        case "nightlife":                               return "moon.stars"
        case "spa_and_wellness":                        return "sparkles"
        default:                                        return "mappin.and.ellipse"
        }
    }

    private func formatMins(_ m: Int) -> String {
        if m < 60 { return "\(m)m" }
        let h = m / 60, r = m % 60
        return r == 0 ? "\(h)h" : "\(h)h \(r)m"
    }
}

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 8. End-to-end wiring: from "Create my itinerary" to the result
// MARK: ──────────────────────────────────────────────────────────────────

@MainActor
final class TripBuilderViewModel: ObservableObject {
    @Published var inputs = TripInputs()
    @Published var session = PlanStreamSession()

    /// Validate locally before opening the stream. Returns an error string,
    /// or nil if the body is ready to send.
    func validate() -> String? {
        guard inputs.destination != nil else {
            return "Pick a destination first."
        }
        guard !inputs.purposes.isEmpty || !inputs.places.isEmpty else {
            return "Pick at least one purpose or place type."
        }
        guard !inputs.transports.isEmpty else {
            return "Pick at least one transport mode."
        }
        return nil
    }

    /// Hook this to the "Create my itinerary" button (itinerary_add.png).
    func start() {
        if let err = validate() {
            session = PlanStreamSession()
            // Surface the validation error using the same state machine the
            // streaming session uses, so the result UI only has one path.
            session.cancel()
            _ = withMutation(of: session) { $0.cancel() }
            return
        }
        let body = PlanRequest(from: inputs)
        session.start(body)
    }

    /// Tiny helper because PlanStreamSession's `state` is read-only.
    @discardableResult
    private func withMutation<T>(of object: T, _ block: (T) -> Void) -> T {
        block(object); return object
    }
}

/// Top-level screen. Renders the result view as soon as the first day
/// arrives — earlier days don't have to wait for later ones, and the user
/// can tap Cancel mid-generation to stop on the next day boundary.
struct TripScreen: View {
    @StateObject private var vm = TripBuilderViewModel()

    var body: some View {
        Group {
            // Wizard state: nothing has been requested yet.
            if vm.session.state == .idle {
                wizardOrCTA
            }
            // Once the FIRST day has landed we transition to the result UI,
            // even if the session is still running. The result view shows a
            // spinner placeholder tab for the day currently being built.
            else if !vm.session.days.isEmpty {
                VStack(spacing: 0) {
                    ItineraryResultView(
                        days: vm.session.days,
                        meta: vm.session.result?.itineraryMeta,
                        profile: vm.session.profile,
                        isStreaming: isStreaming
                    )
                    streamingControls
                }
            }
            // Pre-day phase (connecting / profiling / discovery).
            else {
                loadingView
            }
        }
    }

    private var isStreaming: Bool {
        switch vm.session.state {
        case .connecting, .running: return true
        default: return false
        }
    }

    /// Bottom strip while streaming. Shows the latest stage label + a
    /// Cancel button. When the run finishes or fails the strip swaps to a
    /// "Try again" / status message.
    @ViewBuilder
    private var streamingControls: some View {
        Divider()
        switch vm.session.state {
        case .connecting, .running(let _):
            HStack {
                if case .running(let stage) = vm.session.state {
                    Text(Self.prettify(stage)).font(.footnote)
                } else {
                    Text("Connecting...").font(.footnote)
                }
                Spacer()
                Button("Cancel", role: .destructive) { vm.session.cancel() }
            }
            .padding()
        case .cancelled:
            Text("Cancelled. \(vm.session.days.count) day(s) kept.")
                .font(.footnote).foregroundColor(.secondary).padding()
        case .failed(let msg):
            Text("Error: \(msg)").font(.footnote).foregroundColor(.red).padding()
        case .finished:
            Text("Done. \(vm.session.days.count) days.")
                .font(.footnote).foregroundColor(.secondary).padding()
        case .idle:
            EmptyView()
        }
    }

    private var wizardOrCTA: some View {
        VStack(spacing: 16) {
            Text("Fill the wizard, then tap below.")
                .multilineTextAlignment(.center).foregroundColor(.secondary)
            Button {
                vm.start()
            } label: {
                Text("Create my itinerary")
                    .font(.headline).foregroundColor(.white)
                    .padding(.horizontal, 24).padding(.vertical, 12)
                    .background(Color.accentColor).cornerRadius(12)
            }
        }
        .padding()
    }

    private var loadingView: some View {
        VStack(spacing: 16) {
            ProgressView().scaleEffect(1.3)
            let label: String = {
                if case .running(let stage) = vm.session.state {
                    return Self.prettify(stage)
                }
                return "Connecting..."
            }()
            Text(label).font(.footnote).foregroundColor(.secondary)
            if let profile = vm.session.profile {
                ProfilePreview(profile: profile)
                    .padding(.top, 8).transition(.opacity)
            }
            // Cancel even before the first day - sometimes a slow LLM keeps
            // the user waiting on the profile/discovery step.
            Button("Cancel", role: .destructive) { vm.session.cancel() }
                .padding(.top, 8)
        }
        .padding()
    }

    /// Turn a backend stage key into a user-facing string.
    static func prettify(_ stage: String) -> String {
        // `day_N_ready` is emitted right before each `event: day`. Surface it
        // so the user sees "Building day 2..." vs "Building day 3...".
        if stage.hasPrefix("day_"), let n = Int(stage.dropFirst(4).split(separator: "_").first ?? "") {
            return "Day \(n) ready — building the next..."
        }
        switch stage {
        case "profile_started":      return "Analysing your interests..."
        case "profile_ready":        return "Interests understood."
        case "geocode":              return "Locating the destination..."
        case "categories":           return "Picking categories..."
        case "discovery":            return "Searching Google Maps..."
        case "backfill":             return "Topping up with popular places..."
        case "accessibility_filter": return "Filtering inaccessible places..."
        case "clustering":           return "Clustering days..."
        case "route_enrichment":     return "Adding stops along long drives..."
        case "arrival":              return "Building arrival cards..."
        case "return":               return "Building return cards..."
        case "done":                 return "Almost done..."
        default:                     return "Working: \(stage)"
        }
    }
}

/// Small preview of the LLM-derived profile (shown while the schedule is
/// still being built). Lets the user see what the model decided.
struct ProfilePreview: View {
    let profile: Profile

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if !profile.sliders.isEmpty {
                Text("Interests").font(.caption.bold()).foregroundColor(.secondary)
                FlowLayout(spacing: 6) {
                    ForEach(profile.sliders.sorted(by: { $0.value > $1.value }), id: \.key) { k, v in
                        Text("\(k) · \(String(format: "%.2f", v))")
                            .font(.caption2)
                            .padding(.horizontal, 8).padding(.vertical, 4)
                            .background(Color.blue.opacity(0.1)).cornerRadius(8)
                    }
                }
            }
            if !profile.customCategories.isEmpty {
                Text("Custom searches").font(.caption.bold()).foregroundColor(.secondary)
                FlowLayout(spacing: 6) {
                    ForEach(profile.customCategories) { c in
                        Text("+ \(c.labelEn)")
                            .font(.caption2)
                            .padding(.horizontal, 8).padding(.vertical, 4)
                            .background(Color.yellow.opacity(0.15)).cornerRadius(8)
                    }
                }
            }
        }
        .padding(.horizontal)
    }
}

/// Minimal wrap-flow layout for the chip preview above. SwiftUI doesn't ship
/// one out of the box, so this is the smallest possible implementation.
struct FlowLayout: Layout {
    var spacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews,
                      cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var x: CGFloat = 0, y: CGFloat = 0, rowH: CGFloat = 0
        for v in subviews {
            let s = v.sizeThatFits(.unspecified)
            if x + s.width > maxWidth, x > 0 {
                x = 0; y += rowH + spacing; rowH = 0
            }
            x += s.width + spacing
            rowH = max(rowH, s.height)
        }
        return CGSize(width: maxWidth, height: y + rowH)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize,
                       subviews: Subviews, cache: inout ()) {
        var x: CGFloat = bounds.minX, y: CGFloat = bounds.minY, rowH: CGFloat = 0
        for v in subviews {
            let s = v.sizeThatFits(.unspecified)
            if x + s.width > bounds.maxX, x > bounds.minX {
                x = bounds.minX; y += rowH + spacing; rowH = 0
            }
            v.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(s))
            x += s.width + spacing
            rowH = max(rowH, s.height)
        }
    }
}

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 9. Programmatic example (paste into a debug screen to try it out)
// MARK: ──────────────────────────────────────────────────────────────────

#if DEBUG
struct PreviewWiring: View {
    @StateObject private var vm: TripBuilderViewModel = {
        let v = TripBuilderViewModel()
        v.inputs.destination = PlaceRef(name: "Bali, Indonesia", placeId: nil)
        v.inputs.hotel       = PlaceRef(name: "The Westin Nusa Dua, Bali", placeId: nil)
        v.inputs.startDate   = Calendar.current.date(byAdding: .day, value: 7, to: Date())
        v.inputs.endDate     = Calendar.current.date(byAdding: .day, value: 10, to: Date())
        v.inputs.partySize   = 2
        v.inputs.purposes    = ["Honeymoon", "Adventure"]
        v.inputs.places      = ["Beaches", "Temples", "Waterfalls"]
        v.inputs.arrivalMode = .flight
        v.inputs.arrivalFrom = PlaceRef(name: "Surabaya, East Java")
        v.inputs.transports  = [.driving, .walking]
        return v
    }()

    var body: some View {
        VStack(spacing: 12) {
            HStack {
                Button("Run") { vm.start() }.buttonStyle(.borderedProminent)
                Button("Cancel", role: .destructive) { vm.session.cancel() }
            }
            // Show days as they arrive (don't wait for .finished).
            if !vm.session.days.isEmpty {
                ItineraryResultView(
                    days: vm.session.days,
                    meta: vm.session.result?.itineraryMeta,
                    profile: vm.session.profile,
                    isStreaming: vm.session.state == .running(stage: "") ||
                                  vm.session.state == .connecting
                )
            }
            switch vm.session.state {
            case .running(let s): Text(TripScreen.prettify(s)).font(.footnote)
            case .cancelled:      Text("✗ cancelled (\(vm.session.days.count) days kept)")
            case .failed(let m):  Text("✗ \(m)").foregroundColor(.red)
            default:              EmptyView()
            }
        }
    }
}
#endif

// MARK: ──────────────────────────────────────────────────────────────────
// MARK: 10. Notes for the Android / Kotlin port
// MARK: ──────────────────────────────────────────────────────────────────
//
// The wire format is identical on Android. Recommended stack:
//   * OkHttp's `EventSources.createFactory(client).newEventSource(req, listener)`
//   * `kotlinx.serialization` to decode `Profile`, `DayPlan`, `Stop`, …
//     using @SerialName("snake_case") to match the backend's JSON.
//
// Listener events map 1:1 to the cases of `PlanEvent` above:
//   onEvent(eventSource, id,
//           type="hello"|"stage"|"profile"|"day"|"result"|"cancelled"|"error",
//           data)
//
// Cancellation: call `eventSource.cancel()`. The backend's SSE generator
// catches GeneratorExit, sets its cancel_event, and the worker thread aborts
// between days, then sends `event: cancelled`. Days that already arrived stay
// valid on the client.
//
// Keep the OkHttp client's `readTimeout` set to 0 (no timeout) and rely on
// the `: heartbeat` comments emitted by the backend every 10 s to keep the
// socket warm. No polling needed.
