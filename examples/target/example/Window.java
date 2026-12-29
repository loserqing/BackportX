package example;
public class Window {
    public static int length(int end) { return length(0, end); }
    public static int length(int start, int end) {
        return end - start;
    }
}
