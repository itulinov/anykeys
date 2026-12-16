#include "../paste.hpp"
#include <cassert>

struct State {
    unsigned depressed, latched, locked, group;
    bool operator==(const State&) const = default;
};

struct Seat {
    State client;
    unsigned events = 0;
    void sendKeyboardMods(unsigned depressed, unsigned latched, unsigned locked, unsigned group) {
        client = {depressed, latched, locked, group};
        ++events;
    }
};

int main() {
    constexpr State cases[] = {{}, {0, 0, 0, 1}, {0, 0, 2, 0}, {4, 1, 2, 1}};
    for (const auto state : cases) {
        for (int success = 0; success <= 1; ++success) {
            Seat seat{state};
            int requests = 0;
            const bool result = pasteAndRestore(seat, state, [&] {
                ++requests;
                seat.sendKeyboardMods(0, 0, 0, 0);
                return success != 0;
            });
            assert(result == success);
            assert(requests == 1 && seat.events == 2);
            assert(seat.client == state);
        }
    }
}
