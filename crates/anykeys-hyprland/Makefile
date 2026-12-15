TARGET ?= ../../target/release
CXXFLAGS += -std=c++23 -fPIC $(shell pkg-config --cflags hyprland)
.PHONY: all
all:
	cargo build --release -p anykeys-hyprland
	$(CXX) $(CXXFLAGS) -shared plugin.cpp $(TARGET)/libanykeys_hyprland.a -Wl,--exclude-libs,ALL -o $(TARGET)/anykeys.so

.PHONY: test
test: all
	$(CXX) $(CXXFLAGS) tests/signals.cpp $(TARGET)/libanykeys_hyprland.a -lhyprutils -lhyprgraphics -lxkbcommon -lwayland-server -o $(TARGET)/signals
	dir=$$(mktemp -d) && trap 'rmdir "$$dir"' EXIT && XDG_CONFIG_HOME=$$dir $(TARGET)/signals
