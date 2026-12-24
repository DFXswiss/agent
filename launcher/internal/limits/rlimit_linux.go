package limits

// rlimitNproc is RLIMIT_NPROC on Linux, where the tests of the launcher run; the launcher itself runs on macOS.
const rlimitNproc = 6
