namespace Acme.Domain.Shipping;

public class Parcel
{
    public int Weight { get; init; }

    public bool Heavy() => Weight > 20;
}
