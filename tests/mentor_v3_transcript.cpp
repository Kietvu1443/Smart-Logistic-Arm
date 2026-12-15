#include "controller.h"

#include <iostream>
#include <sstream>
#include <string>

namespace {

bool token(char (&result)[mentor::kTokenLength + 1]) {
    static unsigned value = 0;
    constexpr char hex[] = "0123456789abcdef";
    unsigned number = ++value;
    for (size_t i = mentor::kTokenLength; i; number /= 16) result[--i] = hex[number % 16];
    result[mentor::kTokenLength] = '\0';
    return true;
}

void emit(void*, const char* data, size_t size) {
    std::cout.write(data, size);
}

unsigned nibble(char value) {
    return value >= 'a' ? value - 'a' + 10 : value - '0';
}

}  // namespace

int main() {
    mentor::Controller controller(mentor::kSimulatedProfiles, token, emit);
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream command(line);
        uint32_t now = 0;
        std::string verb, parcel, cycle, data;
        unsigned station = 0, value = 0, clear = 0;
        command >> now >> verb;
        using mentor::Station;
        if (verb == "RX" && command >> data) {
            for (size_t i = 0; i + 1 < data.size(); i += 2) {
                controller.receive(static_cast<uint8_t>(nibble(data[i]) * 16 + nibble(data[i + 1])), now);
            }
        } else if (verb == "EMPTY") {
            controller.confirmEmptyScale(true);
        } else if (verb == "ENCODER" && command >> value) {
            controller.observeEncoder(value, now);
        } else if (verb == "STATION" && command >> station >> parcel >> cycle >> value >> clear) {
            if (station >= static_cast<unsigned>(Station::Count)) return 1;
            controller.observeStation(static_cast<Station>(station), parcel.c_str(), cycle.c_str(), value, clear, now);
        } else if (verb == "INTAKE" && command >> parcel >> cycle >> value) {
            controller.observeIntake(parcel.c_str(), cycle.c_str(), value, now);
        } else if (verb == "WEIGH" && command >> parcel >> cycle) {
            if (!controller.startWeighing(parcel.c_str(), cycle.c_str(), now)) return 1;
        } else if (verb == "SCALE" && command >> value) {
            controller.scaleConversion(static_cast<int32_t>(value), now);
        } else if (verb == "PERSIST" && command >> parcel >> data) {
            if (!controller.recordWeight(parcel.c_str(), data.c_str(), now)) return 1;
        } else if (verb == "LIFT") {
            if (!controller.beginLift(now)) return 1;
        } else if (verb == "GRIP" && command >> parcel >> data) {
            controller.confirmGrip(parcel.c_str(), data.c_str(), now);
        } else if (verb == "CUSTODY" && command >> parcel >> cycle >> data) {
            controller.observeSortingCustody(parcel.c_str(), cycle.c_str(), data.c_str(), true, now);
        } else if (verb == "INSPECT" && command >> station >> parcel >> value) {
            if (!controller.recordInspection(parcel.c_str(), static_cast<Station>(station), value, now)) return 1;
        } else if (verb == "FINISH" && command >> parcel) {
            if (!controller.finishParcel(parcel.c_str(), true, now)) return 1;
        } else if (verb == "SERVICE") {
            controller.service(now);
        } else {
            return 1;
        }
        std::cout << ".\n" << std::flush;
    }
}
