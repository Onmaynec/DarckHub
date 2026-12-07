"""POSIX launcher for platforms without prlimit; exec in a separate process."""
import os
import resource
import sys


def main():
    memory, cpu, file_size, descriptors = map(int, sys.argv[1:5])
    for key, limit in ((resource.RLIMIT_AS,memory), (resource.RLIMIT_CPU,cpu),
                       (resource.RLIMIT_FSIZE,file_size), (resource.RLIMIT_NOFILE,descriptors),
                       (resource.RLIMIT_CORE,0)):
        _, hard = resource.getrlimit(key)
        effective = min(hard,limit) if hard != resource.RLIM_INFINITY else limit
        resource.setrlimit(key,(effective,effective))
    os.execvpe(sys.argv[5],sys.argv[5:],os.environ)


if __name__ == '__main__':
    main()
