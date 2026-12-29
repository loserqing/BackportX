package example;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

public class FocusTest {
    @Test void emptyRange() { assertEquals(0, Window.length(2, 2)); }
}
