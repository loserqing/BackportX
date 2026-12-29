package example;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

public class SignedRangeTest {
    @Test void callersRelyOnDirection() {
        assertEquals(-3, Window.length(5, 2));
    }
}
