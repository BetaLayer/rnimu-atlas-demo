using System;
using System.Threading;
public class TestTunnel {
    public static int Main(string[] args) {
        if (args.Length == 1 && args[0] == "--version") {
            Console.WriteLine("atlas-offline-ci-fixture-v1");
            return 0;
        }
        var url = Array.IndexOf(args, "--url");
        Uri endpoint;
        if (url < 0 || url + 1 >= args.Length || !Uri.TryCreate(args[url + 1], UriKind.Absolute, out endpoint) ||
            endpoint.Scheme != "http" || endpoint.Host != "127.0.0.1") return 2;
        Console.Error.WriteLine("| https://atlas-ci-fixture.trycloudflare.com |");
        Thread.Sleep(Timeout.Infinite);
        return 0;
    }
}
