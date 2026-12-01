namespace Acme.Domain.Billing;

public class Invoice
{
    private readonly List<int> _lines = new();

    public Invoice(int first)
    {
        if (first > 0) _lines.Add(first);
    }

    public int Total()
    {
        var sum = 0;
        foreach (var line in _lines)
        {
            if (line > 0 && line < 2000)
                sum += line;
        }
        return sum;
    }

    public string Size => Total() switch
    {
        0 => "empty",
        < 100 => "small",
        _ => "large",
    };

    public string Untested(string? name)
    {
        return name?.Trim() ?? "none";
    }

    public class Line
    {
        public int Amount { get; set; }
        public bool IsCredit() => Amount < 0;
    }
}
