TARGET ?= ../../target/release
CXXFLAGS += -std=c++23 -fPIC $(shell pkg-config --cflags hyprland)
.PHONY: all
all:
	cargo build --release -p anykeys-hyprland
	$(CXX) $(CXXFLAGS) $(shell pkg-config --cflags lua) -shared paste.cpp -o $(TARGET)/anykeys-paste.so
	$(CXX) $(CXXFLAGS) -shared plugin.cpp $(TARGET)/libanykeys_hyprland.a -Wl,--exclude-libs,ALL -o $(TARGET)/anykeys.so

.PHONY: test test-paste
test-paste:
	mkdir -p "$(TARGET)"
	$(CXX) -std=c++23 tests/paste.cpp -o "$(TARGET)/test-paste"
	"$(TARGET)/test-paste"

test: all test-paste
	$(CXX) $(CXXFLAGS) tests/signals.cpp $(TARGET)/libanykeys_hyprland.a -lhyprutils -lhyprgraphics -lxkbcommon -lwayland-server -o $(TARGET)/signals
	dir=$$(mktemp -d) && trap 'rmdir "$$dir"' EXIT && XDG_CONFIG_HOME=$$dir $(TARGET)/signals
