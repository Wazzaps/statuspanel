// Runs the command in its arguments as a child, so macOS asks for permissions in the name of the app that it's in.
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>

extern char** environ;
static volatile pid_t child;

static void forward(int signal) {
    if (child > 0) kill(child, signal);
}

int main(int argc, char** argv) {
    if (argc < 2) return 64;
    pid_t pid;
    int error = posix_spawn(&pid, argv[1], NULL, NULL, argv + 1, environ);
    if (error != 0) {
        fprintf(stderr, "can't run %s: %s\n", argv[1], strerror(error));
        return 127;
    }
    child = pid;
    signal(SIGTERM, forward);
    signal(SIGINT, forward);
    int status;
    while (waitpid(pid, &status, 0) < 0) {}
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
