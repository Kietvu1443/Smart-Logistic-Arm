#include <cassert>

#include "weight_window.h"

int main() {
  WeightWindow<3> window;
  const long manualOffset = -241937;
  long offset = manualOffset;
  const auto add = [&](long change) {
    return window.add(manualOffset + change, 100.0f, 2.0f, 3.0f, manualOffset, offset);
  };
  const auto confirmEmpty = [&]() {
    return window.confirmEmpty(offset, manualOffset, 100.0f, 2.0f, 3.0f);
  };

  assert(!confirmEmpty());
  add(50000);
  add(49999);
  assert(!window.stable(100.0f, 2.0f));
  add(50001);
  assert(window.stable(100.0f, 2.0f));
  assert(offset == manualOffset);
  assert(!confirmEmpty());
  add(0);
  assert(!window.stable(100.0f, 2.0f));
  add(140);
  add(200);
  assert(window.stable(100.0f, 2.0f));
  assert(offset == manualOffset);

  assert(confirmEmpty());
  assert(window.pending() && window.count() == 0);
  assert(add(100) == AutoTareResult::None);
  assert(add(110) == AutoTareResult::None);
  assert(add(120) == AutoTareResult::Applied);
  assert(offset == manualOffset + 110);
  assert(add(125) == AutoTareResult::None);
  assert(offset == manualOffset + 110);

  assert(confirmEmpty());
  assert(add(100) == AutoTareResult::None);
  assert(add(301) == AutoTareResult::Cancelled);
  assert(!window.pending() && offset == manualOffset + 110);

  window.reset();
  add(100);
  add(110);
  add(120);
  assert(confirmEmpty());
  assert(add(0) == AutoTareResult::None);
  assert(add(201) == AutoTareResult::Cancelled);
  assert(offset == manualOffset + 110);

  window.reset();
  add(110);
  add(120);
  add(100);
  assert(confirmEmpty());
  add(110);
  window.reset();  // A sensor fault clears both stability and empty confirmation.
  assert(!window.pending() && !window.stable(100.0f, 2.0f));
  assert(add(110) == AutoTareResult::None);
  assert(add(110) == AutoTareResult::None);
  assert(add(110) == AutoTareResult::None);
  assert(offset == manualOffset + 110);
}
