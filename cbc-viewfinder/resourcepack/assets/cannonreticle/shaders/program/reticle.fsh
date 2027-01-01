#version 150

uniform sampler2D DiffuseSampler;
uniform vec2 OutSize;

in vec2 texCoord;
out vec4 fragColor;

// 1 inside a centre dot and four arms that are "width" pixels wide.
float cross(vec2 p, float width, float from, float to) {
    float side = min(p.x, p.y), along = max(p.x, p.y);
    return side < width && (along < width || (along > from && along < to)) ? 1.0 : 0.0;
}

void main() {
    vec3 color = texture(DiffuseSampler, texCoord).rgb;
    vec2 p = abs(texCoord - 0.5) * OutSize;
    float unit = max(1.0, floor(OutSize.y / 96.0));
    color = mix(color, vec3(0.0), 0.65 * cross(p, unit * 2.0, unit * 2.0, unit * 9.0));
    color = mix(color, vec3(1.0, 0.25, 0.25), cross(p, unit, unit * 3.0, unit * 8.0));
    fragColor = vec4(color, 1.0);
}
